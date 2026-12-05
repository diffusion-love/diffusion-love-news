import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("haiku_backfill", ROOT / "scripts" / "haiku_backfill.py")
hb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hb)
ti = hb.ti

ITEM = {"id": "n-0123456789", "title": "FLUX.2 [klein] 9B ships a LoRA trainer",
        "summary": "Black Forest Labs released FLUX.2 klein 9B with `diffusers` support today for everyone."}
GOOD = {"title": "FLUX.2 [klein] 9B dobija LoRA trener",
        "summary": "Black Forest Labs je danas objavio FLUX.2 klein 9B sa podrskom za `diffusers` za sve."}


class HaikuBackfill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.work = root / "haiku"
        self._saved = ti.OUT
        ti.OUT = root / "translations"
        self.corpus = {ITEM["id"]: ITEM}

    def tearDown(self):
        ti.OUT = self._saved
        self.tmp.cleanup()

    def test_prepare_then_ingest(self):
        files = hb.prepare("sr", 40, self.corpus, self.work)
        self.assertEqual(len(files), 1)
        entries = json.loads(files[0].read_text(encoding="utf-8"))
        self.assertEqual(entries[0]["id"], ITEM["id"])
        # a second prepare must not queue the same id twice
        self.assertEqual(hb.prepare("sr", 40, self.corpus, self.work), [])
        out = files[0].with_name("chunk-000.out.json")
        out.write_text(json.dumps({ITEM["id"]: GOOD}), encoding="utf-8")
        summary = hb.ingest("sr", self.corpus, self.work)
        self.assertEqual(summary["written"], 1)
        rec = ti.records("sr")[ITEM["id"]]
        self.assertEqual(rec["source_sha256"], entries[0]["source_hash"])
        self.assertTrue(json.loads((ti.OUT / "sr" / "_index.json").read_text(encoding="utf-8"))[ITEM["id"]]["fresh"])
        self.assertEqual(hb.prepare("sr", 40, self.corpus, self.work), [])

    def test_bad_entries_are_rejected_and_parked(self):
        for bad in ({**GOOD, "title": "Флукс"}, ITEM_COPY := {k: ITEM[k] for k in GOOD}):
            files = hb.prepare("sr", 40, self.corpus, self.work)
            self.assertEqual(len(files), 1)
            files[0].with_name(files[0].name.replace(".in.", ".out.")).write_text(
                json.dumps({ITEM["id"]: bad}), encoding="utf-8")
            summary = hb.ingest("sr", self.corpus, self.work)
            self.assertEqual(summary["written"], 0)
        rejected = json.loads((self.work / "sr" / "rejected.json").read_text(encoding="utf-8"))
        self.assertEqual(rejected[ITEM["id"]]["attempts"], 2)
        self.assertFalse((ti.OUT / "sr" / f"{ITEM['id']}.json").exists())


if __name__ == "__main__":
    unittest.main()
