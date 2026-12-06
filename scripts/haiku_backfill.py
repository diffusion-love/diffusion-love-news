"""Backfill translations through Claude Haiku subagents instead of the paid API.

Selection, hashing, validation and writing are translate_items.py's own (imported, not copied),
so records, `_index.json` and the `<lang>.json` bundle are exactly what that script produces.

  py -3 scripts/haiku_backfill.py prepare --lang sr [--chunk 40]
      writes var/haiku/<lang>/chunk-NNN.in.json: a list of {id, source_hash, fields} for every
      missing or stale pair, newest items first. Ids already sitting in a pending chunk, and ids
      rejected MAX_TRIES times for the current English, are skipped.
  py -3 scripts/haiku_backfill.py ingest --lang sr
      reads chunk-NNN.out.json (a JSON object id -> {field: translation}), validates each entry
      with translate_items.check_translation plus a per-field "left in English" check, writes the
      valid ones, rebuilds the bundle, lists the rest in var/haiku/<lang>/rejected.json and
      moves the processed chunk files to var/haiku/<lang>/done/.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("translate_items", Path(__file__).with_name("translate_items.py"))
ti = importlib.util.module_from_spec(_spec)
sys.modules["translate_items"] = ti
_spec.loader.exec_module(ti)

WORK = ti.ROOT / "var" / "haiku"
MODEL = "claude-haiku (Claude Code subagent)"
MAX_TRIES = 3  # first attempt plus two retries
CHUNK_RE = re.compile(r"^chunk-(\d{3,})\.in\.json$")


def lang_dir(lang: str, work: Path | None = None) -> Path:
    return (work or WORK) / lang


def chunk_files(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("chunk-*.in.json") if CHUNK_RE.match(p.name))


def load_rejected(folder: Path) -> dict:
    path = folder / "rejected.json"
    return ti.load_json(path) if path.is_file() else {}


def prepare(lang: str, size: int, corpus=None, work: Path | None = None) -> list[Path]:
    corpus = corpus if corpus is not None else ti.items()
    folder = lang_dir(lang, work)
    folder.mkdir(parents=True, exist_ok=True)
    pending = set()
    for p in chunk_files(folder):
        pending.update(e["id"] for e in ti.load_json(p))
    rejected = load_rejected(folder)
    pairs = ti.newest_first(ti.missing_pairs([lang], corpus))
    todo = []
    for _, item_id in pairs:
        sha = ti.source_hash(ti.source_fields(corpus[item_id]))
        entry = rejected.get(item_id)
        if item_id in pending or (entry and entry.get("sha") == sha and entry.get("attempts", 0) >= MAX_TRIES):
            continue
        todo.append(item_id)
    numbers = [int(CHUNK_RE.match(p.name).group(1)) for p in chunk_files(folder)]
    numbers += [int(m.group(1)) for p in (folder / "done").glob("chunk-*.in.json")
                if (m := CHUNK_RE.match(p.name))] if (folder / "done").is_dir() else []
    n = max(numbers, default=-1) + 1
    written = []
    for start in range(0, len(todo), size):
        entries = [{"id": i, "source_hash": ti.source_hash(ti.source_fields(corpus[i])),
                    "fields": ti.source_fields(corpus[i])} for i in todo[start:start + size]]
        path = folder / f"chunk-{n:03d}.in.json"
        ti.write_json(path, entries)
        written.append(path)
        n += 1
    return written


def extra_checks(lang: str, source: dict[str, str], fields: dict[str, str]) -> None:
    """Rules on top of check_translation: no long field may come back unchanged English."""
    for key, src in source.items():
        if key == "title" and ti.name_tokens(src):
            continue  # a title built around a model name ("4C4D: 4 Camera 4D Gaussian Splatting") may stay as is
        if len(src.split()) >= 6 and fields[key] == src:
            raise ValueError(f"{key}: left in English")


def ingest(lang: str, corpus=None, work: Path | None = None) -> dict:
    corpus = corpus if corpus is not None else ti.items()
    folder = lang_dir(lang, work)
    run = ti.Run(corpus)
    rejected = load_rejected(folder)
    done = folder / "done"
    reasons: dict[str, str] = {}
    for in_path in chunk_files(folder):
        out_path = in_path.with_name(in_path.name.replace(".in.json", ".out.json"))
        if not out_path.is_file():
            continue
        entries = ti.load_json(in_path)
        try:
            answers = ti.load_json(out_path)
            if not isinstance(answers, dict):
                raise ValueError("output is not a JSON object")
        except (ValueError, json.JSONDecodeError) as e:
            answers, reasons_all = {}, f"output unreadable: {e}"
        else:
            reasons_all = "no answer"
        for e in entries:
            item_id = e["id"]
            before = len(run.failed)
            answer = answers.get(item_id)
            if answer is None:
                run.fail(lang, item_id, reasons_all)
            else:
                try:
                    source = ti.source_fields(corpus[item_id]) if item_id in corpus else {}
                    if source and isinstance(answer, dict) and set(answer) == set(source):
                        fields = {k: str(v).strip() for k, v in answer.items()}
                        extra_checks(lang, source, fields)
                    run.accept(lang, item_id, e["source_hash"], answer, MODEL)
                except ValueError as err:
                    run.fail(lang, item_id, str(err), json.dumps(answer, ensure_ascii=False))
            if len(run.failed) > before:
                reasons[item_id] = run.failed[-1]["reason"]
            else:
                rejected.pop(item_id, None)
        done.mkdir(exist_ok=True)
        in_path.replace(done / in_path.name)
        out_path.replace(done / out_path.name)
    for item_id, reason in reasons.items():
        sha = ti.source_hash(ti.source_fields(corpus[item_id])) if item_id in corpus else ""
        old = rejected.get(item_id)
        tries = old["attempts"] + 1 if old and old.get("sha") == sha else 1
        rejected[item_id] = {"sha": sha, "attempts": tries, "reason": reason[:200]}
    if run.langs:
        ti.bundle(lang, corpus)
    folder.mkdir(parents=True, exist_ok=True)
    ti.write_json(folder / "rejected.json", rejected)
    summary = {"written": run.ok, "rejected_now": len(reasons),
               "parked": sum(1 for v in rejected.values() if v["attempts"] >= MAX_TRIES)}
    print(f"{lang}: written {summary['written']}, rejected now {summary['rejected_now']}, "
          f"parked after {MAX_TRIES} tries {summary['parked']}")
    return summary


def recheck(lang: str, corpus=None, work: Path | None = None) -> int:
    """Re-validate answers kept under var/translate/rejected/<lang>/ with the current checker."""
    corpus = corpus if corpus is not None else ti.items()
    folder = lang_dir(lang, work)
    rejected = load_rejected(folder)
    run = ti.Run(corpus)
    for path in sorted((ti.STATE / "rejected" / lang).glob("n-*.txt")):
        item_id = path.stem
        if item_id not in corpus or ti.record_path(lang, item_id).is_file():
            continue
        try:
            answer = json.loads(path.read_text(encoding="utf-8"))
            sha = ti.source_hash(ti.source_fields(corpus[item_id]))
            before = len(run.failed)
            if isinstance(answer, dict) and set(answer) == set(ti.source_fields(corpus[item_id])):
                extra_checks(lang, ti.source_fields(corpus[item_id]), {k: str(v) for k, v in answer.items()})
            run.accept(lang, item_id, sha, answer, MODEL)
            if len(run.failed) == before:
                rejected.pop(item_id, None)
        except (ValueError, json.JSONDecodeError):
            continue
    if run.langs:
        ti.bundle(lang, corpus)
    ti.write_json(folder / "rejected.json", rejected)
    print(f"{lang}: recheck accepted {run.ok}")
    return run.ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("prepare")
    s.add_argument("--lang", required=True, choices=sorted(ti.LANGS))
    s.add_argument("--chunk", type=int, default=40)
    s = sub.add_parser("ingest")
    s.add_argument("--lang", required=True, choices=sorted(ti.LANGS))
    s = sub.add_parser("recheck")
    s.add_argument("--lang", required=True, choices=sorted(ti.LANGS))
    args = ap.parse_args(argv)
    if args.cmd == "recheck":
        recheck(args.lang)
    elif args.cmd == "prepare":
        files = prepare(args.lang, args.chunk)
        print(f"{args.lang}: {len(files)} new chunks" + (f" ({files[0].name}..{files[-1].name})" if files else ""))
    else:
        ingest(args.lang)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
