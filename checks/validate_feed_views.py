"""validate_feed_views.py -- the head/cards views are a faithful slice of the feed.

Crossweft validator (python -m crossweft validators). Contract of the four derived files the SPA
loads first (scripts/build_views.py):

  V1  news/head.json cards == the first 60 ids of news/_index.json, in that order
  V2  news/cards.json cards == every id of _index.json, in that order
  V3  a card has none of the dropped fields and has date, has_research, links_total, id, title, summary
  V4  translations/<lang>/head.json items are a subset of the first 60 ids, cards.json of the bundle,
      with only title/summary/evolution_summary, values equal to translations/<lang>.json
  V5  head/cards are byte-identical to what build_views derives now (nothing stale)

--self-test plants each defect in a tiny feed and requires it to fail, and the clean feed to pass.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve()
ROOT = next((p for p in HERE.parents if (p / "crossweft.json").is_file()), None)
if ROOT is None:
    sys.exit("[ERR] no crossweft.json above this validator -- misconfigured")
_spec = importlib.util.spec_from_file_location("build_views", ROOT / "scripts" / "build_views.py")
bv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bv)

REQUIRED_CARD = ("id", "title", "summary", "date", "has_research", "links_total", "category", "entry_type", "tags")


def _load(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def check(root: Path) -> list[str]:
    news = root / "news"
    fails: list[str] = []
    index_ids = [e["id"] for e in _load(news / "_index.json")]
    records = _load(news / "all.json")["records"]
    head = _load(news / "head.json")
    cards = _load(news / "cards.json")
    head_ids = [c["id"] for c in head["cards"]]
    if head_ids != index_ids[: bv.HEAD_SIZE]:
        fails.append("V1 head.json is not the first 60 of _index.json")
    if [c["id"] for c in cards["cards"]] != index_ids:
        fails.append("V2 cards.json does not list every _index.json id in order")
    for c in cards["cards"]:
        bad = [k for k in bv.CARD_DROPPED if k in c]
        missing = [k for k in REQUIRED_CARD if k not in c]
        if bad or missing:
            fails.append(f"V3 card {c.get('id')}: dropped fields present {bad}, required missing {missing}")
            break
    expected = bv.feed_views(records, _load(news / "all.json")["generated_at"])
    for name in bv.FEED_VIEW_NAMES:
        if (news / name).read_bytes().replace(b"\r\n", b"\n") != expected[name]:
            fails.append(f"V5 {name} is stale: run python scripts/build_news.py")
    for bundle_path in sorted((news / "translations").glob("[!_]*.json")):
        lang = bundle_path.stem
        bundle = _load(bundle_path)
        thead = _load(news / "translations" / lang / "head.json")["items"]
        tcards = _load(news / "translations" / lang / "cards.json")["items"]
        if not set(thead) <= set(index_ids[: bv.HEAD_SIZE]):
            fails.append(f"V4 {lang}/head.json has ids outside the head")
        for i, fields in tcards.items():
            if set(fields) - set(bv.TRANSLATION_FIELDS) or any(fields[k] != bundle[i].get(k) for k in fields):
                fails.append(f"V4 {lang}/cards.json {i} differs from the bundle")
                break
        exp = bv.translation_views(lang, bundle, index_ids)
        for name in bv.TRANSLATION_VIEW_NAMES:
            if (news / "translations" / lang / name).read_bytes().replace(b"\r\n", b"\n") != exp[name]:
                fails.append(f"V5 {lang}/{name} is stale: run python scripts/build_news.py")
    return fails


def _record(i: int) -> dict:
    return {"id": f"n-{i:010x}", "title": f"t{i}", "summary": f"s{i}", "research_notes": "b", "category": "c",
            "entry_type": "news", "tags": [], "links": [], "source": {"posted_at": f"2026-12-{i + 1:02d}"}}


def _write(root: Path, rel: str, value) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, bytes):
        path.write_bytes(value)
    else:
        path.write_text(json.dumps(value), encoding="utf-8")


def _feed(root: Path, mutate=None) -> None:
    records = sorted((_record(i) for i in range(5)), key=bv.order_key, reverse=True)
    _write(root, "news/_index.json", [{"id": r["id"]} for r in records])
    _write(root, "news/all.json", {"generated_at": "t", "records": records})
    for name, content in bv.feed_views(records, "t").items():
        _write(root, f"news/{name}", content)
    order = [r["id"] for r in records]
    bundle = {i: {"title": "T", "summary": "S", "research_notes": "n"} for i in order}
    _write(root, "news/translations/de.json", bundle)
    _write(root, "news/translations/_rejected.json", {})  # the parked list is no language
    for name, content in bv.translation_views("de", bundle, order).items():
        _write(root, f"news/translations/de/{name}", content)
    if mutate:
        mutate(root)


def _edit(rel: str, fn):
    def go(root: Path) -> None:
        path = root / rel
        doc = json.loads(path.read_text(encoding="utf-8"))
        fn(doc)
        path.write_text(json.dumps(doc), encoding="utf-8")
    return go


def self_test() -> int:
    cases = {
        "clean": (None, ""),
        "head reordered": (_edit("news/head.json", lambda d: d["cards"].reverse()), "V1"),
        "cards missing one": (_edit("news/cards.json", lambda d: d["cards"].pop()), "V2"),
        "card keeps research_notes": (_edit("news/cards.json", lambda d: d["cards"][0].update(research_notes="x")), "V3"),
        "translation card has a body field": (
            _edit("news/translations/de/cards.json",
                  lambda d: next(iter(d["items"].values())).update(research_notes="x")), "V4"),
        "stale view": (_edit("news/translations/de/head.json", lambda d: d["items"].popitem()), "V5"),
    }
    bad = []
    for name, (mutate, expected) in cases.items():
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _feed(root, mutate)
            fails = check(root)
            ok = (not fails) if not expected else any(f.startswith(expected) for f in fails)
            if not ok:
                bad.append(f"{name}: expected {expected or 'pass'}, got {fails}")
    for line in bad:
        print(f"[SELF-TEST FAIL] {line}")
    if bad:
        return 1
    print(f"SELF-TEST: checks={len(cases)}")
    return 0


def main(argv: list[str]) -> int:
    if "--self-test" in argv:
        return self_test()
    fails = check(ROOT)
    news = ROOT / "news"
    langs = len(list((news / "translations").glob("[!_]*.json")))
    files = len(bv.FEED_VIEW_NAMES) + langs * len(bv.TRANSLATION_VIEW_NAMES)
    # Crossweft's runner needs proof the validator examined something; it accepts exactly
    # "SCANNED: files=N items=M" (runner.SCANNED_RE), so the language count goes on its own line.
    print(f"SCANNED: files={files} items={len(_load(news / '_index.json'))}")
    print(f"languages: {langs}")
    for line in fails:
        print(f"[FAIL] {line}")
    print("feed views: " + ("invalid" if fails else "valid"))
    return 1 if fails else 0


sys.exit(main(sys.argv[1:]))
