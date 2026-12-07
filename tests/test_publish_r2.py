import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))


def load(name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


r2 = load("r2_s3")
pub = load("publish_r2")
gc = load("gc_r2")


class FakeS3:
    """In-memory stand-in for R2Client."""

    def __init__(self):
        self.objects: dict[str, dict] = {}
        self.puts: list[str] = []

    def get_object(self, key):
        o = self.objects.get(key)
        return o["body"] if o else None

    def put_object(self, key, body, content_type, content_encoding=None, cache_control=None):
        self.puts.append(key)
        self.objects[key] = {"body": body, "type": content_type, "encoding": content_encoding,
                             "cache": cache_control, "modified": datetime.now(timezone.utc)}

    def delete_object(self, key):
        self.objects.pop(key, None)

    def list_objects(self, prefix):
        for key, o in sorted(self.objects.items()):
            if key.startswith(prefix):
                yield key, o["modified"], len(o["body"])

    def age(self, key, hours):
        self.objects[key]["modified"] = datetime.now(timezone.utc) - timedelta(hours=hours)


class Repo:
    def __init__(self, path: Path):
        self.path = path
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.path, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, files: dict[str, str | None], msg="c") -> str:
        for rel, text in files.items():
            p = self.path / rel
            if text is None:
                p.unlink()
                continue
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD")


class PublishTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.repo = Repo(Path(self._tmp.name))
        self.c1 = self.repo.commit({
            "news/_meta.json": '{"a":1}', "news/_index.json": "[]", "news/items/n-1.json": '{"id":"n-1"}',
            "news/items/n-2.json": '{"id":"n-2"}', "news/translations/de.json": '{"x":"ä"}',
            "news/translations/de/head.json": "{}", "news/translations/de/n-1.json": "{}",
            "outside/readme.txt": "not in news",
        })
        self.s3 = FakeS3()
        self.log = []

    def run_publish(self, sha, **kw):
        return pub.publish(self.s3, sha, cwd=self.repo.path, log=self.log.append, **kw)

    def ref(self):
        return json.loads(self.s3.objects["refs/main"]["body"])["sha"]

    def test_seed_uploads_gzip_blobs_trees_commit_and_ref(self):
        self.assertEqual(self.run_publish(self.c1), 0)
        blob = self.repo.git("rev-parse", f"{self.c1}:news/items/n-1.json")
        obj = self.s3.objects[f"b/{blob}"]
        self.assertEqual(gzip.decompress(obj["body"]), b'{"id":"n-1"}')
        self.assertEqual((obj["type"], obj["encoding"]), ("application/json", "gzip"))
        self.assertIn("immutable", obj["cache"])
        root = self.repo.git("rev-parse", f"{self.c1}:news")
        tree = json.loads(self.s3.objects[f"t/{root}"]["body"])
        self.assertEqual(tree["items"][0], "tree")
        self.assertEqual(tree["_meta.json"], ["blob", self.repo.git("rev-parse", f"{self.c1}:news/_meta.json")])
        self.assertIsNone(self.s3.objects[f"t/{root}"]["encoding"])
        record = json.loads(self.s3.objects[f"c/{self.c1}"]["body"])
        self.assertEqual(record["tree"], root)
        self.assertEqual(sorted(record["spa"]), ["_index.json", "_meta.json", "translations/de.json",
                                                 "translations/de/head.json"])
        self.assertEqual(self.ref(), self.c1)
        self.assertEqual(sum(k.startswith("b/") for k in self.s3.objects), 6)  # 7 files in news/, 6 distinct blobs

    def test_gzip_is_deterministic(self):
        self.run_publish(self.c1)
        blob = self.repo.git("rev-parse", f"{self.c1}:news/_meta.json")
        self.assertEqual(self.s3.objects[f"b/{blob}"]["body"], gzip.compress(b'{"a":1}', 9, mtime=0))

    def test_second_publish_uploads_only_the_difference(self):
        self.run_publish(self.c1)
        c2 = self.repo.commit({"news/items/n-2.json": '{"id":"n-2","v":2}'})
        self.s3.puts.clear()
        self.run_publish(c2)
        kinds = sorted(k[:2] for k in self.s3.puts)
        # the changed blob, trees news/ and news/items/, the commit record and the ref
        self.assertEqual(kinds, ["b/", "c/", "refs"[:2], "t/", "t/"])
        self.assertEqual(self.ref(), c2)

    def test_no_news_change_still_moves_the_ref(self):
        self.run_publish(self.c1)
        c2 = self.repo.commit({"outside/readme.txt": "changed"})
        self.s3.puts.clear()
        self.run_publish(c2)
        self.assertEqual(sorted(self.s3.puts), sorted([f"c/{c2}", "refs/main"]))

    def test_same_sha_is_a_noop(self):
        self.run_publish(self.c1)
        self.s3.puts.clear()
        self.assertEqual(self.run_publish(self.c1), 0)
        self.assertEqual(self.s3.puts, [])

    def test_ref_is_forward_only(self):
        c2 = self.repo.commit({"news/items/n-2.json": "{}"})
        c3 = self.repo.commit({"news/items/n-3.json": "{}"})
        self.run_publish(c3)
        self.assertEqual(self.run_publish(c2), 0)
        self.assertEqual(self.ref(), c3)
        self.assertIn(f"c/{c2}", self.s3.objects)  # the record is still written

    def test_diverged_commit_does_not_move_the_ref(self):
        self.repo.git("checkout", "-q", "-b", "other", self.c1)
        other = self.repo.commit({"news/items/n-9.json": "{}"})
        self.repo.git("checkout", "-q", "main")
        c2 = self.repo.commit({"news/items/n-2.json": "{}"})
        self.run_publish(c2)
        self.run_publish(other)
        self.assertEqual(self.ref(), c2)
        self.run_publish(other, force_ref=True)
        self.assertEqual(self.ref(), other)

    def test_unknown_published_commit_fails_without_writing(self):
        self.s3.put_object("refs/main", json.dumps({"sha": "0" * 40}).encode(), "application/json")
        self.s3.puts.clear()
        self.assertEqual(self.run_publish(self.c1), 1)
        self.assertEqual(self.s3.puts, [])

    def test_seed_flag_reuploads_everything(self):
        self.run_publish(self.c1)
        self.s3.puts.clear()
        self.run_publish(self.c1, seed=True)
        self.assertEqual(sum(k.startswith("b/") for k in self.s3.puts), 6)

    def test_dry_run_lists_without_credentials(self):
        c2 = self.repo.commit({"news/items/n-2.json": '{"v":2}'})
        lines = []
        with mock.patch.object(pub, "ROOT", self.repo.path), mock.patch.object(pub, "git", lambda *a, **k: subprocess.run(
                ["git", *a], cwd=self.repo.path, check=True, capture_output=True, input=k.get("input")).stdout):
            pub.dry_run(c2, self.c1, log=lines.append)
        self.assertTrue(any(l.startswith("b/") and "items/n-2.json" in l for l in lines))
        self.assertIn("1 blobs, 2 trees (of 6 / 4)", lines[-1])

    def test_main_without_credentials_exits_2(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith("R2_")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(pub.main(["--sha", self.c1]), 2)


class GcTest(unittest.TestCase):
    def setUp(self):
        self.s3 = FakeS3()
        self.put_commit("c1", "T1", {"a": ["blob", "B1"], "d": ["tree", "T2"]})
        self.s3.put_object("t/T2", json.dumps({"x": ["blob", "B2"]}).encode(), "application/json")
        self.s3.put_object("b/B1", b"1", "application/json")
        self.s3.put_object("b/B2", b"2", "application/json")
        self.s3.put_object("refs/main", json.dumps({"sha": "c1"}).encode(), "application/json")

    def put_commit(self, sha, tree, entries):
        self.s3.put_object(f"c/{sha}", json.dumps({"sha": sha, "tree": tree}).encode(), "application/json")
        self.s3.put_object(f"t/{tree}", json.dumps(entries).encode(), "application/json")

    def test_keeps_reachable_and_young_deletes_old_unreferenced(self):
        self.s3.put_object("b/OLD", b"x", "application/json")
        self.s3.put_object("b/FRESH", b"x", "application/json")
        self.s3.age("b/OLD", 48)
        self.put_commit("c0", "T0", {"o": ["blob", "B0"]})
        self.s3.put_object("b/B0", b"0", "application/json")
        for key in ("c/c0", "t/T0", "b/B0"):
            self.s3.age(key, 24 * 5)
        doomed = gc.collect(self.s3, 3, 24, log=lambda *_: None)
        self.assertEqual(sorted(doomed), ["b/B0", "b/OLD", "c/c0", "t/T0"])

    def test_young_commit_keeps_its_objects(self):
        self.put_commit("c2", "T3", {"o": ["blob", "B3"]})
        self.s3.put_object("b/B3", b"3", "application/json")
        for key in ("t/T3", "b/B3"):
            self.s3.age(key, 30)
        self.assertEqual(gc.collect(self.s3, 3, 24, log=lambda *_: None), [])

    def test_aborts_without_ref(self):
        del self.s3.objects["refs/main"]
        with self.assertRaises(gc.Abort):
            gc.collect(self.s3, 3, 24, log=lambda *_: None)

    def test_aborts_on_missing_tree(self):
        del self.s3.objects["t/T2"]
        with self.assertRaises(gc.Abort):
            gc.collect(self.s3, 3, 24, log=lambda *_: None)


class SigV4Test(unittest.TestCase):
    def test_aws_documented_get_object_example(self):
        out = r2.sign("GET", "/test.txt", "", {"host": "examplebucket.s3.amazonaws.com", "range": "bytes=0-9"},
                      "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855", "20130524T000000Z",
                      "AKIA" + "IOSFODNN7EXAMPLE"  # the key id from the AWS SigV4 documentation, "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", region="us-east-1")
        self.assertIn("Signature=f0e8bdb87c964420e857bd35b5d6ed310bd44f0170aba48dd91039c6036bdb41", out["authorization"])


if __name__ == "__main__":
    unittest.main()
