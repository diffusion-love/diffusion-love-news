"""Publish the news/ tree of a commit to the R2 bucket that the diffusion.love Worker reads.

Layout (git's own object model, content-addressed by git ids; see README "R2 mirror"):

    b/<blob-sha1>      file bytes, gzip (mtime 0), Content-Encoding: gzip. Immutable.
    t/<tree-sha1>      {"<name>": ["blob"|"tree", "<id>"], ...} for one directory under news/. Immutable.
    c/<commit-sha>     {sha, tree, published_at, spa: {"<path>": "<blob id>"}}
    refs/main          {sha, published_at}; moves forward only (merge-base --is-ancestor).

Only objects missing from the previously published commit are uploaded (all of them when there is
no ref yet). Exit 0 = published (or nothing to do), 1 = failure, 2 = no credentials.

    python scripts/publish_r2.py --sha <commit>
    python scripts/publish_r2.py --sha HEAD --base HEAD~3 --dry-run     # list, touch nothing
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from r2_s3 import R2Client, load_env_file  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
IMMUTABLE = "public, max-age=31536000, immutable"
REVALIDATE = "no-cache"
WORKERS = 16
CHUNK = 400  # blobs read from git and uploaded per round
SPA_FILES = ("_meta.json", "_community.json", "head.json", "cards.json", "_index.json", "all.json",
             "_projects.json", "_organizations.json", "_tasks.json")
SPA_TRANSLATION_VIEWS = ("head.json", "cards.json")


def git(*args: str, cwd: Path = ROOT, input: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, input=input, check=True, capture_output=True).stdout


def commit_exists(sha: str, cwd: Path = ROOT) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{sha}^{{commit}}"], cwd=cwd, capture_output=True).returncode == 0


def snapshot(sha: str, cwd: Path = ROOT) -> dict:
    """The news/ tree of a commit: root tree id, trees {id: {name: [type, id]}}, blobs {id: path}."""
    root = git("rev-parse", f"{sha}:news", cwd=cwd).decode().strip()
    out = git("ls-tree", "-r", "-t", "-z", f"{sha}:news", cwd=cwd).decode("utf-8")
    dir_id = {"": root}
    trees: dict[str, dict] = {root: {}}
    blobs: dict[str, str] = {}
    for rec in filter(None, out.split("\0")):
        meta, path = rec.split("\t", 1)
        _, kind, oid = meta.split()
        if kind == "commit":  # submodule: not part of the feed
            continue
        parent, _, name = path.rpartition("/")
        trees[dir_id[parent]][name] = [kind, oid]
        if kind == "tree":
            dir_id[path] = oid
            trees.setdefault(oid, {})
        else:
            blobs.setdefault(oid, path)
    return {"root": root, "trees": trees, "blobs": blobs, "paths": paths_of(trees, root)}


def paths_of(trees: dict, root: str) -> dict[str, str]:
    """{path under news/: blob id} for every file."""
    found: dict[str, str] = {}
    stack = [("", root)]
    while stack:
        prefix, tid = stack.pop()
        for name, (kind, oid) in trees[tid].items():
            if kind == "tree":
                stack.append((f"{prefix}{name}/", oid))
            else:
                found[f"{prefix}{name}"] = oid
    return found


def spa_map(paths: dict[str, str]) -> dict[str, str]:
    """What the SPA reads at start: aggregates, per-language views and full bundles that exist."""
    spa = {p: paths[p] for p in SPA_FILES if p in paths}
    for path, oid in paths.items():
        parts = path.split("/")
        if parts[0] != "translations":
            continue
        if len(parts) == 2 and parts[1].endswith(".json"):
            spa[path] = oid
        elif len(parts) == 3 and parts[2] in SPA_TRANSLATION_VIEWS:
            spa[path] = oid
    return dict(sorted(spa.items()))


def blob_bytes(ids: list[str], cwd: Path = ROOT) -> list[tuple[str, bytes]]:
    """Read blobs with one `git cat-file --batch` call."""
    out = git("cat-file", "--batch", cwd=cwd, input=("\n".join(ids) + "\n").encode())
    result, pos = [], 0
    for oid in ids:
        end = out.index(b"\n", pos)
        header = out[pos:end].split()
        if len(header) != 3 or header[0].decode() != oid or header[1] != b"blob":
            raise RuntimeError(f"git cat-file: unexpected header for {oid}: {out[pos:end]!r}")
        size = int(header[2])
        result.append((oid, out[end + 1:end + 1 + size]))
        pos = end + 1 + size + 1
    return result


def content_type(path: str) -> str:
    return "application/json" if path.endswith(".json") else "text/plain; charset=utf-8"


def tree_body(entries: dict) -> bytes:
    return json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_ancestor(old: str, new: str, cwd: Path = ROOT) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", old, new], cwd=cwd, capture_output=True).returncode == 0


def publish(client, sha: str, cwd: Path = ROOT, seed: bool = False, force_ref: bool = False, log=print) -> int:
    sha = git("rev-parse", "--verify", f"{sha}^{{commit}}", cwd=cwd).decode().strip()
    ref_raw = client.get_object("refs/main")
    current = json.loads(ref_raw)["sha"] if ref_raw else None
    if current == sha and not seed:
        log(f"refs/main is already {sha[:10]}: nothing to do")
        return 0
    if current and not force_ref and not commit_exists(current, cwd):
        log(f"error: published commit {current} is not in this clone (fetch the full history, or --force-ref)")
        return 1

    new = snapshot(sha, cwd)
    old = snapshot(current, cwd) if current and not seed and commit_exists(current, cwd) else None
    old_blobs = set(old["blobs"]) if old else set()
    old_trees = set(old["trees"]) if old else set()
    todo_blobs = [b for b in new["blobs"] if b not in old_blobs]
    todo_trees = [t for t in new["trees"] if t not in old_trees]
    log(f"{sha[:10]}: {len(todo_blobs)} blobs and {len(todo_trees)} trees to upload "
        f"(of {len(new['blobs'])} / {len(new['trees'])}; published {current[:10] if current else 'none'})")

    def put_blob(item: tuple[str, bytes]) -> None:
        oid, data = item
        client.put_object(f"b/{oid}", gzip.compress(data, 9, mtime=0), content_type(new["blobs"][oid]),
                          content_encoding="gzip", cache_control=IMMUTABLE)

    def put_tree(tid: str) -> None:
        client.put_object(f"t/{tid}", tree_body(new["trees"][tid]), "application/json", cache_control=IMMUTABLE)

    with ThreadPoolExecutor(WORKERS) as pool:
        for i in range(0, len(todo_blobs), CHUNK):
            list(pool.map(put_blob, blob_bytes(todo_blobs[i:i + CHUNK], cwd)))
        list(pool.map(put_tree, todo_trees))

    record = {"sha": sha, "tree": new["root"], "published_at": now_iso(), "spa": spa_map(new["paths"])}
    client.put_object(f"c/{sha}", tree_body(record), "application/json", cache_control=REVALIDATE)

    if current and not force_ref and not is_ancestor(current, sha, cwd):
        log(f"refs/main stays at {current[:10]}: {sha[:10]} is not a descendant of it (forward-only)")
        return 0
    client.put_object("refs/main", tree_body({"sha": sha, "published_at": record["published_at"]}),
                      "application/json", cache_control=REVALIDATE)
    log(f"refs/main -> {sha}")
    return 0


def dry_run(sha: str, base: str | None, log=print) -> int:
    new = snapshot(sha)
    old = snapshot(base) if base else None
    blobs = [b for b in new["blobs"] if not old or b not in old["blobs"]]
    trees = [t for t in new["trees"] if not old or t not in old["trees"]]
    for b in blobs:
        log(f"b/{b}  {new['blobs'][b]}")
    for t in trees:
        log(f"t/{t}")
    spa = spa_map(new["paths"])
    log(f"c/{git('rev-parse', sha).decode().strip()}  spa={len(spa)} files")
    log(f"{len(blobs)} blobs, {len(trees)} trees (of {len(new['blobs'])} / {len(new['trees'])})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--sha", required=True, help="commit whose news/ tree is published")
    ap.add_argument("--dry-run", action="store_true", help="list the objects, touch nothing in R2")
    ap.add_argument("--base", help="dry run only: count objects against this commit instead of all")
    ap.add_argument("--seed", action="store_true", help="upload every object even when a ref exists")
    ap.add_argument("--force-ref", action="store_true", help="move refs/main even if not forward")
    ap.add_argument("--env-file", help="KEY=VALUE file with the R2 credentials (unset variables only)")
    args = ap.parse_args(argv)
    if args.base and not args.dry_run:
        ap.error("--base is for --dry-run only")
    if args.dry_run:
        return dry_run(args.sha, args.base)
    if args.env_file:
        load_env_file(args.env_file)
    client = R2Client.from_env()
    if client is None:
        print("R2_ACCOUNT_ID, R2_ACCESS_KEY_ID and R2_SECRET_ACCESS_KEY are required", file=sys.stderr)
        return 2
    return publish(client, args.sha, seed=args.seed, force_ref=args.force_ref)


if __name__ == "__main__":
    sys.exit(main())
