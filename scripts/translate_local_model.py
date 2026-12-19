"""Answer translation job files with a local open model, in batches on one GPU.

Reads the <lang>-NNN.json files that `translate_items.py jobs` writes and writes
<lang>-NNN.answer.json next to them (id -> translated fields), the format `ingest`
checks. Answers are written after every batch, and a run that is cut off continues
where it stopped: ids already answered are not asked again.

    python scripts/translate_local_model.py JOBS_DIR --model /path/to/Qwen3.5-9B [--limit N]

2026-12-19 on one H200 ( transformers 5.19, flash-linear-attention 0.6.1): 15737 items in
12 languages took ~3.3 h at batch 64; `ingest` accepted 15453 of 15672 answers (98.6 %). The
answers carry the model name given to `ingest --model`, so they can be found and redone later.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

FENCE_RE = re.compile(r"^```(?:json)?\s*\n(.*)\n```$", re.S)


def parse_answer(text: str):
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    fence = FENCE_RE.match(text)
    if fence:
        text = fence.group(1)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in the answer")
    return json.loads(text[start:end + 1])


def load_work(folder: Path, limit: int | None):
    """(job name, id, system prompt, fields) for every item not answered yet."""
    work, answers = [], {}
    for job_path in sorted(folder.glob("*-[0-9][0-9][0-9].json")):
        name = job_path.stem
        job = json.loads(job_path.read_text(encoding="utf-8"))
        answer_path = folder / f"{name}.answer.json"
        answers[name] = json.loads(answer_path.read_text(encoding="utf-8")) if answer_path.exists() else {}
        for item_id, fields in job["items"].items():
            if item_id not in answers[name]:
                work.append((name, item_id, job["instructions"], fields))
    return (work[:limit] if limit else work), answers


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--model", required=True)
    ap.add_argument("--batch", type=int, default=32)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()
    folder = Path(args.folder)
    work, answers = load_work(folder, args.limit)
    print(f"{len(work)} items to answer", flush=True)
    if not work:
        return 0

    import torch  # GPU machine only; the parsing and resume logic above runs without it
    from transformers import AutoModelForImageTextToText, AutoTokenizer

    tok =AutoTokenizer.from_pretrained(args.model)
    tok.padding_side = "left"
    model = AutoModelForImageTextToText.from_pretrained(args.model, dtype=torch.bfloat16).to("cuda")
    model.eval()

    prompts = [tok.apply_chat_template(
        [{"role": "system", "content": system},
         {"role": "user", "content": json.dumps(fields, ensure_ascii=False, indent=1)}],
        tokenize=False, add_generation_prompt=True, enable_thinking=False)
        for _, _, system, fields in work]
    lengths = [len(tok(p).input_ids) for p in prompts]
    order = sorted(range(len(work)), key=lambda i: lengths[i])  # similar lengths share a batch

    started, done, failed, out_tokens = time.time(), 0, 0, 0
    for start in range(0, len(order), args.batch):
        idx = order[start:start + args.batch]
        enc = tok([prompts[i] for i in idx], return_tensors="pt", padding=True).to("cuda")
        # The source user text (fields only) is about a third of the prompt; a translation into
        # CJK or Cyrillic takes up to ~2x the English tokens, so 2x the longest prompt is ample.
        new = min(4096, 2 * max(lengths[i] for i in idx))
        with torch.inference_mode():
            out = model.generate(**enc, max_new_tokens=new, do_sample=False)
        touched = set()
        for row, i in enumerate(idx):
            name, item_id, _, fields = work[i]
            gen = out[row, enc.input_ids.shape[1]:]
            out_tokens += int((gen != tok.pad_token_id).sum())
            try:
                answer = parse_answer(tok.decode(gen, skip_special_tokens=True))
                if not isinstance(answer, dict) or set(answer) != set(fields):
                    raise ValueError("keys differ from the input")
                answers[name][item_id] = answer
                touched.add(name)
                done += 1
            except (ValueError, json.JSONDecodeError) as exc:
                failed += 1
                print(f"  no answer {name} {item_id}: {exc}", flush=True)
        for name in touched:
            (folder / f"{name}.answer.json").write_text(
                json.dumps(answers[name], ensure_ascii=False, indent=1), encoding="utf-8")
        spent = time.time() - started
        print(f"{done + failed}/{len(work)} answered {done} failed {failed} "
              f"{spent:.0f}s {out_tokens / spent:.0f} tok/s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
