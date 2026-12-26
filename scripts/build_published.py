"""Build news/_published.json: the day each item went public and the day its text last changed.

The feed itself stores only the post date (source.posted_at). The site needs two more dates:
the sitemap lastmod (the day a page appeared or changed) and the Atom feed, which carries only
fresh news. Both come from git history of main, so nothing new has to be stored by hand:

    published  first-parent commit of main that added news/items/<id>.json
    modified   last first-parent commit that changed the text of the item (TEXT_FIELDS)
    locales    per language: the later of `modified` and the last change of the text in
               news/translations/<lang>/<id>.json (absent when there is no translation)

New tags, links between items and service fields do not move a day: Google asks for dates that
follow a significant change of the page and stops trusting lastmod otherwise
(https://developers.google.com/search/docs/crawling-indexing/sitemaps/build-sitemap).

A file that is in the working tree but not yet in history (a feed pull request being built
locally) gets today's UTC date; so does a file whose text changed in the working tree.

    python scripts/build_published.py          rebuild news/_published.json
    python scripts/build_published.py --check  exit 1 if the committed file is stale

Exit 0 = written / current, 1 = stale (--check), 2 = could not build (no git, shallow clone).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT_NAME = "_published.json"
SCHEMA = "published-v1"
ITEM_PATH = re.compile(r"^news/items/(n-[0-9a-f]{10})\.json$")
TRANSLATION_PATH = re.compile(r"^news/translations/([A-Za-z-]+)/(n-[0-9a-f]{10})\.json$")
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TEXT_FIELDS = ("title", "summary", "research_notes")
BLOBS_AT_ONCE = 500  # 2026-12-26: the whole history in one reply took 8.8 GB and stalled a 32 GB PC


class BuildError(Exception):
    pass


def git(root: Path, *args: str) -> str:
    env = dict(os.environ, TZ="UTC", LC_ALL="C")
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                              encoding="utf-8", env=env, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise BuildError(f"git {args[0]}: {exc}") from exc
    if done.returncode != 0:
        raise BuildError(f"git {' '.join(args[:2])}: {done.stderr.strip()}")
    return done.stdout


def page_text(raw: bytes) -> bytes:
    """Digest of what a reader of the page reads; tags, links between items and service fields are not in it."""
    try:
        record = json.loads(raw)
    except ValueError as exc:
        raise BuildError(f"a news file in history is not JSON: {exc}") from exc
    read = json.dumps([record.get(key) or "" for key in TEXT_FIELDS], sort_keys=True)
    return hashlib.sha256(read.encode()).digest()


def read_texts(root: Path, blobs: list[str]) -> dict[str, bytes]:
    """blob id -> page_text, BLOBS_AT_ONCE blobs per `git cat-file --batch`."""
    texts: dict[str, bytes] = {}
    for first in range(0, len(blobs), BLOBS_AT_ONCE):
        part = blobs[first:first + BLOBS_AT_ONCE]
        done = subprocess.run(["git", "-C", str(root), "cat-file", "--batch"], input="\n".join(part).encode() + b"\n",
                              capture_output=True, timeout=600)
        if done.returncode != 0:
            raise BuildError(f"git cat-file: {done.stderr.decode(errors='replace').strip()}")
        out, at = done.stdout, 0
        for blob in part:
            line_end = out.index(b"\n", at)
            head = out[at:line_end].split()
            if len(head) != 3 or head[0].decode() != blob:
                raise BuildError(f"git cat-file: no blob {blob}")
            size = int(head[2])
            texts[blob] = page_text(out[line_end + 1:line_end + 1 + size])
            at = line_end + size + 2
    return texts


def history(root: Path) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """path -> day its text last changed, day it was added, newest blob; from main's first-parent history."""
    if git(root, "rev-parse", "--is-shallow-repository").strip() == "true":
        raise BuildError("shallow clone: the publish days need full history (actions/checkout fetch-depth: 0)")
    out = git(root, "log", "--first-parent", "--diff-merges=first-parent", "--no-renames",
              "--date=format-local:%Y-%m-%d", "--format=%x00%cd", "--raw", "--no-abbrev",
              "--", "news/items", "news/translations")
    versions: dict[str, list[tuple[str, str]]] = {}  # newest first, as git log prints them
    day = None
    for line in out.splitlines():
        if line.startswith("\x00"):
            day = line[1:].strip()
            if not DATE.match(day):
                raise BuildError(f"unexpected commit date {day!r}")
            continue
        if not line.startswith(":") or day is None:
            continue
        meta, path = line.split("\t", 1)
        if not (ITEM_PATH.match(path) or TRANSLATION_PATH.match(path)):
            continue  # the language indexes: megabytes a version, and no day is asked of them
        blob = meta.split()[3]
        if blob.strip("0"):  # all zeros = the commit deleted the file
            versions.setdefault(path, []).append((day, blob))
    texts = read_texts(root, list(dict.fromkeys(blob for v in versions.values() if len(v) > 1 for _, blob in v)))
    changed: dict[str, str] = {}
    for path, v in versions.items():
        steps = zip(v, v[1:])
        changed[path] = next((d for (d, blob), (_, older) in steps if texts[blob] != texts[older]), v[-1][0])
    return changed, {p: v[-1][0] for p, v in versions.items()}, {p: v[0][1] for p, v in versions.items()}


def worktree_changes(root: Path) -> set[str]:
    out = git(root, "status", "--porcelain", "--no-renames", "-uall", "--", "news/items", "news/translations")
    return {line[3:].strip().strip('"') for line in out.splitlines() if len(line) > 3}


def build(root: Path, today: str | None = None) -> dict:
    today = today or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    changed, added, newest_blob = history(root)
    dirty = worktree_changes(root)
    committed = read_texts(root, sorted({newest_blob[rel] for rel in dirty if rel in newest_blob}))

    def text_day(rel: str) -> str:
        if rel not in changed:
            return today
        if rel in dirty and page_text((root / rel).read_bytes()) != committed[newest_blob[rel]]:
            return today
        return changed[rel]

    news = root / "news"
    items: dict[str, dict] = {}
    for path in sorted((news / "items").glob("n-*.json")):
        rel = f"news/items/{path.name}"
        item_id = path.stem
        published = added.get(rel, today)
        items[item_id] = {"published": published, "modified": max(text_day(rel), published), "locales": {}}
    for path in sorted((news / "translations").glob("*/n-*.json")):
        rel = f"news/translations/{path.parent.name}/{path.name}"
        entry = items.get(path.stem)
        if entry is None:
            continue
        entry["locales"][path.parent.name] = max(text_day(rel), entry["modified"])
    return {"schema": SCHEMA, "items": items}


def render(data: dict) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        body = render(build(root))
    except BuildError as exc:
        print(f"UNKNOWN: {exc}", file=sys.stderr)
        return 2
    target = root / "news" / OUT_NAME
    if args.check:
        if not target.is_file() or target.read_bytes() != body:
            print(f"{target.relative_to(root)} is stale: run python scripts/build_published.py", file=sys.stderr)
            return 1
        print("publish days are current")
        return 0
    target.write_bytes(body)
    print(f"wrote {target.relative_to(root)}: {len(json.loads(body)['items'])} items")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
