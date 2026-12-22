"""Machine-translate the text of feed items into the site's other languages.

English in news/items/ is the source of truth. A translation lives next to the feed, one
file per item and language, and records the SHA-256 of the English text it was made from:

  news/translations/<lang>/<id>.json   the record (source hash, model, date, fields)
  news/translations/<lang>/_index.json  derived: id -> title, translated_at, fresh
  news/translations/<lang>.json         derived: id -> fields, the bundle the site loads

Only title, summary, research_notes and evolution.summary are translated. `plan` compares the
stored hash with the current English text, so only new and changed items are sent again.
A result is written only after it passes the checks below; anything else is reported by
`collect` and kept under var/translate/rejected/ for diagnosis, never published:
  - the same fields come back, none empty;
  - every URL and every `inline code` span is byte-identical;
  - every name/version token that mixes letters and digits (FLUX.2, U1.5-8B, SDXL) survives;
  - the text is actually in the target script/language and has a sane length.

  py -3 scripts/translate_items.py publish [--lang de ...] [--only n-xxxxxxxxxx ...] [--since YYYY-MM-DD] [--mode auto|sync|batch] [--dry-run]
  py -3 scripts/translate_items.py backfill [--lang ja ...] [--chunk N] [--dry-run]
  py -3 scripts/translate_items.py plan    [--lang de ...]
  py -3 scripts/translate_items.py submit  --lang de [--limit N] [--only n-xxxxxxxxxx ...]
  py -3 scripts/translate_items.py status  <batch_id>
  py -3 scripts/translate_items.py collect <batch_id>
  py -3 scripts/translate_items.py jobs    --lang de [...] --out var/translate/jobs/<run> [--size N]
  py -3 scripts/translate_items.py ingest  var/translate/jobs/<run> --model <model id>
  py -3 scripts/translate_items.py bundle  [--lang de ...]
  py -3 scripts/translate_items.py check [--complete [--since YYYY-MM-DD]]
  py -3 scripts/translate_items.py import-legacy <translations.json> --lang ru

`publish` is the publish-time step: it translates every missing or stale (item, language) pair
into ALL languages in LANGS and fails (exit 1) if any pair is still missing afterwards.
`backfill` does the same through the Message Batches API in resumable chunks, for a large gap
(a newly added language). Both only touch missing or stale pairs, so they are idempotent.
`check --complete` fails when a published item lacks a fresh translation in any language.

submit/status/collect/publish/backfill need ANTHROPIC_API_KEY. submit/collect/backfill use the
Message Batches API (asynchronous, half price); publish uses the synchronous Messages API for a
few pairs. Exit codes: 0 ok, 1 failures or invalid data, 2 not checked.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ITEMS = ROOT / "news" / "items"
OUT = ROOT / "news" / "translations"
STATE = ROOT / "var" / "translate"
API = "https://api.anthropic.com/v1/messages/batches"
MESSAGES_API = "https://api.anthropic.com/v1/messages"
# Owner routing rule 2026-10-13: execution work runs on Claude Haiku 5.5.
MODEL = "claude-haiku-5-5"
MAX_TOKENS = 4096  # longest item is ~2.8k characters of English across all fields

# The site's language set (diffusion-love-web src/lib/i18n/locales.ts, every locale except the
# English source). The keys are the exact codes the site loads: translations/<code>.json.
LANGS = {
    "ru": "Russian",
    "sr": "Serbian",
    "es": "Spanish",
    "pt-BR": "Brazilian Portuguese",
    "de": "German",
    "id": "Indonesian",
    "it": "Italian",
    "fr": "French",
    "ja": "Japanese",
    "pl": "Polish",
    "zh-CN": "Simplified Chinese",
    "ko": "Korean",
}
# Extra instruction appended to the prompt of a language that needs one.
LANG_NOTES = {
    "sr": "Write Serbian in Latin script (latinica) only. Never use Cyrillic letters.",
    "pt-BR": "Use Brazilian Portuguese spelling and vocabulary, not European Portuguese.",
    "zh-CN": "Use Simplified Chinese characters only, never Traditional.",
    "ko": "Write Korean in Hangul; Latin letters only for the names and identifiers kept above.",
}
FIELDS = ("title", "summary", "research_notes", "evolution_summary")
LEGACY = "legacy"

URL_RE = re.compile(r"https?://[\x21-\x7e]+")
URL_STOP_RE = re.compile(r"[)\]>\"'`]")


def urls(text: str) -> list[str]:
    """URLs of a text: ASCII only, without the punctuation that follows them.

    Chinese and Korean are written without a space after a URL, so a run of
    non-space characters would swallow the next word or a full-width mark.
    """
    found = []
    for raw in URL_RE.findall(text):
        raw = URL_STOP_RE.split(raw, maxsplit=1)[0]
        found.append(raw.rstrip(".,;:!?"))
    return sorted(found)
INLINE_CODE_RE = re.compile(r"`[^`]+`")
# A token that mixes ASCII letters and digits is a model/version name: FLUX.2, U1.5-8B, SD3.5.
NAME_TOKEN_RE = re.compile(r"(?<![\w.\-])[A-Za-z0-9][A-Za-z0-9.\-_/+]*[A-Za-z0-9](?![\w\-])")
ID_RE = re.compile(r"^n-[0-9a-f]{10}$")

SYSTEM = """You translate the text fields of one AI/ML news item from English into {language}.
Readers are engineers and researchers. Produce a faithful, natural, precise translation in the
register of good technical journalism written natively in {language}: no simplification, no added
content, no commentary, no notes about the translation.

Keep exactly as they are, byte for byte:
- URLs, file paths, commands, flags, config keys, code and everything between backticks;
- product, model, library, company, organisation and person names, and model/version identifiers
  such as FLUX.2, SDXL, Qwen2.5-VL-7B, U1.5-8B-MoT (do not transliterate or translate them);
  an English word joined to a name or number by a hyphen is not part of it and is translated
  (K3-related, 1M-token, FP8-labelled, 3-second: keep K3, 1M, FP8, 3, translate the rest);
- numbers and units.
Established English technical terms that {language}-speaking engineers normally keep in English
(LoRA, checkpoint, benchmark, fine-tune, diffusion) may stay in English.

Write every value in {language}, also when the item is about a product, company or country of
another language: an item about a Russian service is still translated from English into {language},
not into Russian, and no value may be left in English.

The input is a JSON object. Answer with one JSON object with exactly the same keys, each value
the translation of the input value. Return only that JSON object, nothing before or after it."""


def system_prompt(lang: str) -> str:
    text = SYSTEM.format(language=LANGS[lang])
    note = LANG_NOTES.get(lang)
    return f"{text}\n\n{note}" if note else text

SCRIPT_CHECK = {
    "ru": re.compile(r"[Ѐ-ӿ]"),
    "zh-CN": re.compile(r"[一-鿿]"),
    "ko": re.compile(r"[가-힯]"),
    "ja": re.compile(r"[぀-ヿ一-鿿]"),
}
# Scripts that must not appear in a language (Serbian is written in Latin script on this site).
SCRIPT_FORBIDDEN = {"sr": re.compile(r"[Ѐ-ӿ]")}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def load_many(paths: list[Path]) -> list:
    """The files' contents in the given order. Opening ~30 000 small files one by one took over 20 minutes on a busy disk."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(load_json, paths))


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    tmp.replace(path)


def source_fields(item: dict) -> dict[str, str]:
    """The translatable English text of one item; empty fields are left out."""
    evolution = item.get("evolution") or {}
    raw = {
        "title": item.get("title"),
        "summary": item.get("summary"),
        "research_notes": item.get("research_notes"),
        "evolution_summary": evolution.get("summary"),
    }
    return {k: v.strip() for k, v in raw.items() if isinstance(v, str) and v.strip()}


def source_hash(fields: dict[str, str]) -> str:
    return sha256(json.dumps(fields, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def items() -> dict[str, dict]:
    out = {}
    for item in load_many(sorted(ITEMS.glob("n-*.json"))):
        if isinstance(item.get("id"), str) and ID_RE.match(item["id"]):
            out[item["id"]] = item
    return out


def record_path(lang: str, item_id: str) -> Path:
    return OUT / lang / f"{item_id}.json"


def records(lang: str) -> dict[str, dict]:
    folder = OUT / lang
    if not folder.is_dir():
        return {}
    paths = sorted(folder.glob("n-*.json"))
    return {p.stem: rec for p, rec in zip(paths, load_many(paths))}


def plan(lang: str, corpus: dict[str, dict]) -> dict[str, list[str]]:
    have = records(lang)
    result: dict[str, list[str]] = {"missing": [], "stale": [], "fresh": [], "orphan": []}
    for item_id, item in corpus.items():
        rec = have.get(item_id)
        if rec is None:
            result["missing"].append(item_id)
        elif rec.get("source_sha256") != source_hash(source_fields(item)):
            result["stale"].append(item_id)
        else:
            result["fresh"].append(item_id)
    result["orphan"] = sorted(set(have) - set(corpus))
    return result


def name_tokens(text: str) -> list[str]:
    """Model/version names that must survive translation byte for byte.

    An English word glued to a name by a hyphen is not part of the name and is translated:
    "K3-related" keeps "K3", "FP8-labelled" keeps "FP8", "mid-2026" and "1.5-second-hop" keep
    nothing. A multiplier ("10x"), an ordinal ("4th") or a counted word ("2-Step") is a number,
    not a name.
    """
    out = []
    for token in NAME_TOKEN_RE.findall(text):
        parts = token.split("-")
        while len(parts) > 1 and re.fullmatch(r"[a-z]+", parts[-1]):
            parts.pop()
        while len(parts) > 1 and re.fullmatch(r"[a-z]+", parts[0]):
            parts.pop(0)
        core = "-".join(parts)
        if re.fullmatch(r"\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)?x|\d*(?:1st|2nd|3rd|\dth)|\d+-[A-Z][a-z]+", core):
            continue
        if re.search(r"[A-Za-z]", core) and re.search(r"\d", core):
            out.append(core)
    return out


WORD_SEGMENT_RE = re.compile(r"[A-Za-z][a-z]+")
QUANTITY_RE = re.compile(r"v?(\d+(?:\.\d+)*)[A-Za-z]{0,3}")
# "100M", "1B", "30B", "1.5k": a count, which a translation may write in the language's own units
# ("1亿", "10억", "mil millones", "1,5 Mrd."). The value must stay, not the digits.
MAGNITUDE_RE = re.compile(r"(\d+(?:\.\d+)?)([kKMBT])")
MAGNITUDE = {"k": 1e3, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}
# Number words of the six feed languages, longest first within a script so "十亿" wins over "亿".
UNIT_WORDS = (
    ("万亿", 1e12), ("千亿", 1e11), ("百亿", 1e10), ("十亿", 1e9), ("亿", 1e8), ("千万", 1e7),
    ("百万", 1e6), ("十万", 1e5), ("万", 1e4), ("千", 1e3),
    ("천억", 1e11), ("백억", 1e10), ("십억", 1e9), ("억", 1e8), ("천만", 1e7), ("백만", 1e6),
    ("십만", 1e5), ("조", 1e12), ("만", 1e4), ("천", 1e3),
    (r"трлн|триллион\w*", 1e12), (r"млрд|миллиард\w*", 1e9), (r"млн|миллион\w*", 1e6), (r"тыс\w*", 1e3),
    (r"mil\s+millones", 1e9), (r"billón|billones", 1e12), (r"millón|millones", 1e6),
    (r"milliards?", 1e9), (r"millions?", 1e6),
    (r"Mrd\.?|Milliarden?", 1e9), (r"Mio\.?|Millionen?", 1e6), (r"Bio\.?|Billionen?", 1e12),
    (r"Tsd\.?|Tausend", 1e3), (r"mille|mil", 1e3),
)
# "1.000" (es/de) and "1 000" (fr/ru) group thousands; "1,5" (de/fr/ru/es) is a decimal.
NUMBER_RE = r"(\d{1,3}(?:[.\u00a0\u202f ]\d{3})+(?![\d,])|\d+(?:[.,]\d+)?)"
UNIT_VALUE_RE = re.compile(
    NUMBER_RE + r"?\s*(" + "|".join(f"(?:{word})" for word, _ in UNIT_WORDS) + r")(?![A-Za-zА-Яа-яё])")
# "Q4" -> "4. Quartal", "cuarto trimestre", "第四季度", "4분기", "IV квартал".
QUARTER_RE = re.compile(r"Q([1-4])")
QUARTER_WORDS = re.compile(r"quarter|Quartal|trimestre|квартал|季度|분기", re.IGNORECASE)
QUARTER_ORDINALS = {
    "1": r"1|I\b|一|первы|перво|erste|primer|premier|1er",
    "2": r"2|II\b|二|втор|zweite|segundo|deuxième|second|2e",
    "3": r"3|III\b|三|трет|dritte|tercer|troisième|3e",
    "4": r"4|IV\b|四|четв[её]рт|vierte|cuarto|quatrième|4e",
}


def _unit_value(word: str) -> float:
    return next(value for pattern, value in UNIT_WORDS if re.fullmatch(pattern, word))


def same_magnitude(token: str, translated: str) -> bool:
    """`token` ("100M") is written as the same value in `translated` ("1亿", "100 млн", "mil millones")."""
    match = MAGNITUDE_RE.fullmatch(token)
    if not match:
        return False
    want = float(match.group(1)) * MAGNITUDE[match.group(2)]
    for found in UNIT_VALUE_RE.finditer(translated):
        number, word = found.group(1), found.group(2)
        if number is None:
            count = 1.0  # "mil millones", "un milliard"
        elif re.fullmatch(r"\d{1,3}(?:[.\u00a0\u202f ]\d{3})+", number):
            count = float(re.sub(r"\D", "", number))
        else:
            count = float(number.replace(",", "."))
        if abs(count * _unit_value(word) - want) <= want * 1e-9:
            return True
    return False


def same_quarter(token: str, translated: str) -> bool:
    """`token` ("Q4") is written as a quarter word with the same quarter ("4. Quartal", "第四季度")."""
    match = QUARTER_RE.fullmatch(token)
    if not match:
        return False
    for word in QUARTER_WORDS.finditer(translated):
        # The ordinal stands next to the word: up to 24 characters before or after it.
        near = translated[max(0, word.start() - 24):word.end() + 24]
        if re.search(rf"(?<![\d]){QUARTER_ORDINALS[match.group(1)]}(?!\d)", near):
            return True
    return False


# "3D" -> "三维" (zh, refused for n-67c356e51d on 2026-12-19), "삼차원" (ko): the dimension as a word.
DIMENSION_RE = re.compile(r"([1-4])D")
DIMENSION_WORDS = {"1": r"一维|일차원", "2": r"二维|이차원", "3": r"三维|삼차원", "4": r"四维|사차원"}


def same_dimension(token: str, translated: str) -> bool:
    match = DIMENSION_RE.fullmatch(token)
    return bool(match) and re.search(DIMENSION_WORDS[match.group(1)], translated) is not None


def name_survives(token: str, translated: str) -> bool:
    """A name token must appear byte for byte, except for the plain English words glued into it.

    "2D-to-3D", "200/month" or "4D-Anchor" contain a word that a faithful translation renders
    ("2D-u-3D", "200/mes"). When a token has such a word segment, only its letter+digit segments
    ("2D", "3D", "4D") must survive; a token without one ("Qwen2.5-VL-7B") must survive whole.
    """
    if token in translated:
        return True
    if token.islower() and token.lower() in translated.lower():
        return True  # a lower-case word like "base64" is capitalised by German ("Base64-Bild")
    quantity = QUANTITY_RE.fullmatch(token)
    if quantity:
        # "2GB" -> "2 GB", "30s" -> "30秒", "v1.5" -> "wersja 1.5", "1D" -> "1次元": the number must stay
        dotted = re.sub(r"(?<=\d),(?=\d)", ".", translated)  # Polish writes 18,5
        if re.search(rf"(?<![\d.]){re.escape(quantity.group(1))}(?![\d]|\.\d)", dotted):
            return True
        if same_dimension(token, translated):
            return True
        return same_magnitude(token, translated)
    if same_quarter(token, translated):
        return True
    segments = re.split(r"[-/]", token)
    if not any(WORD_SEGMENT_RE.fullmatch(s) for s in segments):
        return False
    return all(s in translated for s in segments
               if re.search(r"[A-Za-z]", s) and re.search(r"\d", s))


def check_translation(lang: str, source: dict[str, str], translated) -> dict[str, str]:
    """Return the translated fields, or raise ValueError naming the first broken rule."""
    if not isinstance(translated, dict):
        raise ValueError("answer is not a JSON object")
    if set(translated) != set(source):
        raise ValueError(f"keys {sorted(translated)} != {sorted(source)}")
    out: dict[str, str] = {}
    for key, src in source.items():
        tr = translated[key]
        if not isinstance(tr, str) or not tr.strip():
            raise ValueError(f"{key}: empty")
        tr = tr.strip()
        if urls(src) != urls(tr):
            raise ValueError(f"{key}: URLs changed")
        lost = Counter(INLINE_CODE_RE.findall(src))
        lost.subtract(INLINE_CODE_RE.findall(tr))
        if any(n > 0 for n in lost.values()):
            raise ValueError(f"{key}: inline code lost or changed")
        missing = [t for t in name_tokens(src) if not name_survives(t, tr)]
        if missing:
            raise ValueError(f"{key}: names changed {missing[:3]}")
        ratio = len(tr) / max(1, len(src))
        if not 0.2 <= ratio <= 3.5:
            raise ValueError(f"{key}: length ratio {ratio:.2f}")
        out[key] = tr
    prose = " ".join(out.values())
    forbidden = SCRIPT_FORBIDDEN.get(lang)
    if forbidden is not None and forbidden.search(prose):
        raise ValueError(f"{lang} must not contain Cyrillic letters")
    pattern = SCRIPT_CHECK.get(lang)
    if pattern is not None:
        letters = [c for c in prose if c.isalpha()]
        if letters and sum(1 for c in letters if pattern.match(c)) / len(letters) < 0.25:
            raise ValueError(f"too little {lang} script")
    else:
        long_fields = [k for k, v in source.items() if len(v.split()) >= 6]
        if long_fields and all(out[k] == source[k] for k in long_fields):
            raise ValueError("text left untranslated")
    return out


def parse_answer(text: str):
    text = text.strip()
    fence = re.match(r"^```(?:json)?\s*\n(.*)\n```$", text, re.S)
    if fence:
        text = fence.group(1)
    return json.loads(text)


def bundle(lang: str, corpus: dict[str, dict]) -> int:
    """Rebuild the two derived files of one language from its records."""
    have = records(lang)
    full, index = {}, {}
    for item_id in sorted(have):
        if item_id not in corpus:
            continue
        rec = have[item_id]
        fields = {k: rec[k] for k in FIELDS if isinstance(rec.get(k), str) and rec[k]}
        full[item_id] = fields
        index[item_id] = {
            "title": fields.get("title", ""),
            "translated_at": rec.get("translated_at"),
            "fresh": rec.get("source_sha256") == source_hash(source_fields(corpus[item_id])),
        }
    write_json(OUT / f"{lang}.json", full)
    write_json(OUT / lang / "_index.json", index)
    views = _load_views()
    order = views.ordered_ids(corpus.values())
    for name, content in views.translation_views(lang, full, order).items():
        (OUT / lang / name).write_bytes(content)
    return len(full)


def _load_views():
    import importlib.util
    spec = importlib.util.spec_from_file_location("build_views", Path(__file__).with_name("build_views.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def validate_record(lang: str, item_id: str, rec: dict) -> list[str]:
    errors = []
    if rec.get("id") != item_id or rec.get("lang") != lang:
        errors.append("id/lang mismatch")
    if rec.get("translation") != "machine":
        errors.append("translation must be 'machine'")
    sha = rec.get("source_sha256")
    if not (sha == LEGACY or (isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha))):
        errors.append("source_sha256 missing")
    if not isinstance(rec.get("title"), str) or not rec["title"].strip():
        errors.append("title missing")
    unknown = set(rec) - {"id", "lang", "translation", "model", "translated_at", "source_sha256", *FIELDS}
    if unknown:
        errors.append(f"unknown keys {sorted(unknown)}")
    return errors


class ApiError(Exception):
    """The API cannot be used right now (no key, refused, unreachable). Nothing was accepted from it."""


def api(method: str, url: str, body: dict | None = None):
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ApiError("ANTHROPIC_API_KEY is not set: not checked")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                raw = r.read()
                return json.loads(raw) if r.headers.get_content_type() == "application/json" else raw
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 529) and attempt < 4:
                time.sleep(10 * (attempt + 1))
                continue
            raise ApiError(f"API {method} {url} -> {e.code}: {e.read()[:500]!r}") from None
        except urllib.error.URLError as e:
            if attempt < 4:
                time.sleep(10 * (attempt + 1))
                continue
            raise ApiError(f"API unreachable: {e}") from None


def published_since(corpus: dict[str, dict], since: str | None) -> dict[str, dict]:
    """The items published on or after `since` (news/_published.json); all of them when since is empty.

    An item the day file does not know yet is brand new, so it is kept.
    """
    path = ROOT / "news" / "_published.json"
    if not since:
        return corpus
    days = load_json(path)["items"] if path.is_file() else {}
    return {i: item for i, item in corpus.items() if (days.get(i, {}).get("published") or since) >= since}


MAX_ATTEMPTS = 3  # a pair rejected this many times for the same English text is parked, not re-sent


def parked_path() -> Path:
    return OUT / "_rejected.json"


def load_parked() -> dict[str, dict]:
    path = parked_path()
    return load_json(path) if path.is_file() else {}


def missing_pairs(langs, corpus: dict[str, dict], only=None, since: str | None = None) -> list[tuple[str, str]]:
    """(lang, item id) pairs that have no record or a stale one, for items with translatable text.

    `since` limits only the MISSING pairs to items published on or after that day; an edited (stale)
    item is always selected, however old. A pair rejected MAX_ATTEMPTS times for the current English
    text is parked (news/translations/_rejected.json) and not selected until the English changes or
    --retry-parked clears the file. This is the single selection used by publish, backfill and the gate.
    """
    scope = published_since(corpus, since)
    parked = load_parked()
    pairs = []
    for lang in langs:
        p = plan(lang, corpus)
        todo = only if only else [i for i in p["missing"] if i in scope] + p["stale"]
        for i in todo:
            if i not in corpus or not source_fields(corpus[i]):
                continue
            entry = parked.get(f"{lang}/{i}")
            if entry and entry.get("sha") == source_hash(source_fields(corpus[i])) and entry.get("attempts", 0) >= MAX_ATTEMPTS:
                continue
            pairs.append((lang, i))
    return pairs


def newest_first(pairs: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Order pairs by the item's publish day, newest first (an item the day file lacks is brand new)."""
    path = ROOT / "news" / "_published.json"
    days = load_json(path)["items"] if path.is_file() else {}
    return sorted(pairs, key=lambda p: days.get(p[1], {}).get("published") or "9999-12-31", reverse=True)


def rebuild_bundles(langs, corpus: dict[str, dict]) -> None:
    """Derived files of every language that has records, so records and bundles never disagree."""
    for lang in langs:
        if (OUT / lang).is_dir():
            bundle(lang, corpus)


# Cost estimate. Price: Claude Haiku 5.5, $0.10 input / $0.50 output per million tokens for prompts
# up to 100K tokens (claude-api skill model table, cached 2026-11-03); Message Batches API bills half
# of that (Anthropic batch pricing, 50%). Verify against https://platform.claude.com/docs/en/about-claude/pricing
PRICE_IN_PER_MTOK = 0.10
PRICE_OUT_PER_MTOK = 0.50
BATCH_DISCOUNT = 0.5
CHARS_PER_TOKEN = 4.8  # English source JSON: 1,267,318 chars = 264,832 tokens (cl100k proxy, 2026-12-05)
# Output tokens per source token, measured on the existing records of ru/zh-CN/es/de/fr/ko
# (cl100k proxy tokenizer, 2026-12-05); the other languages are analogues, not measurements.
OUT_RATIO = {"ru": 2.19, "zh-CN": 1.60, "es": 1.47, "de": 1.61, "fr": 1.56, "ko": 2.18,
             "pt-BR": 1.47, "it": 1.47, "id": 1.47, "pl": 1.70, "sr": 2.19, "ja": 2.18}


def estimate(pairs, corpus: dict[str, dict]) -> dict:
    tin = tout = 0
    for lang, item_id in pairs:
        user = json.dumps(source_fields(corpus[item_id]), ensure_ascii=False, indent=1)
        src_tokens = len(user) / CHARS_PER_TOKEN
        tin += (len(system_prompt(lang)) / CHARS_PER_TOKEN) + src_tokens
        tout += src_tokens * OUT_RATIO[lang]
    standard = tin / 1e6 * PRICE_IN_PER_MTOK + tout / 1e6 * PRICE_OUT_PER_MTOK
    return {"pairs": len(pairs), "input_tokens": round(tin), "output_tokens": round(tout),
            "usd_standard": round(standard, 2), "usd_batch": round(standard * BATCH_DISCOUNT, 2)}


def request_params(lang: str, fields: dict[str, str]) -> dict:
    return {"model": MODEL, "max_tokens": MAX_TOKENS, "system": system_prompt(lang),
            "messages": [{"role": "user", "content": json.dumps(fields, ensure_ascii=False, indent=1)}]}


def translate_sync(pairs, corpus: dict[str, dict], run: "Run") -> None:
    """Translate pairs through the synchronous Messages API (full price, answers at once).

    After the first ApiError the remaining pairs are skipped (no point paying retries against a
    refusing API); they are reported as failures without counting as rejected attempts.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    stop = threading.Event()

    def one(pair):
        lang, item_id = pair
        fields = source_fields(corpus[item_id])
        if stop.is_set():
            return pair, None, None, None, None, "skipped after an API error", False
        text = None
        try:
            msg = api("POST", MESSAGES_API, request_params(lang, fields))
            if msg.get("stop_reason") != "end_turn":
                raise ValueError(f"stop_reason {msg.get('stop_reason')}")
            text = "".join(c.get("text", "") for c in msg["content"])
            return pair, source_hash(fields), parse_answer(text), msg.get("model", MODEL), text, None, True
        except ApiError as e:
            stop.set()
            return pair, None, None, None, None, str(e), False
        except (ValueError, KeyError) as e:
            return pair, None, None, None, text, str(e), True

    with ThreadPoolExecutor(max_workers=4) as pool:
        for (lang, item_id), sha, answer, model, text, error, attempt in pool.map(one, pairs):
            if error:
                run.fail(lang, item_id, error, text, attempt=attempt)
            else:
                run.accept(lang, item_id, sha, answer, model, text)


def pending_batches() -> list[str]:
    path = STATE / "pending.json"
    return load_json(path) if path.is_file() else []


def set_pending(ids: list[str]) -> None:
    write_json(STATE / "pending.json", ids)


def submit_batch(pairs, corpus: dict[str, dict]) -> str:
    STATE.mkdir(parents=True, exist_ok=True)
    manifest, requests = {}, []
    for lang, item_id in pairs:
        fields = source_fields(corpus[item_id])
        cid = f"{lang}-{item_id}"
        manifest[cid] = {"lang": lang, "id": item_id, "sha": source_hash(fields)}
        requests.append({"custom_id": cid, "params": request_params(lang, fields)})
    batch = api("POST", API, {"requests": requests})
    (STATE / f"{batch['id']}.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    set_pending(pending_batches() + [batch["id"]])
    return batch["id"]


def wait_for_batch(batch_id: str, poll: int, timeout: int) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        status = api("GET", f"{API}/{batch_id}")["processing_status"]
        if status == "ended":
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)


def collect_pending(args, corpus: dict[str, dict]) -> int:
    """Collect every submitted batch that has not been collected yet; this is what makes a run resumable."""
    failures = 0
    for batch_id in pending_batches():
        print(f"waiting for batch {batch_id}")
        if not wait_for_batch(batch_id, args.poll, args.timeout):
            print(f"batch {batch_id} still running: rerun the same command to resume")
            return 2
        failures += cmd_collect(argparse.Namespace(batch=batch_id)) == 1
        set_pending([b for b in pending_batches() if b != batch_id])
    return 1 if failures else 0


def report_gap(langs, corpus: dict[str, dict], since: str | None = None) -> int:
    left = missing_pairs(langs, corpus, since=since)
    parked = {k for k, v in load_parked().items() if v.get("attempts", 0) >= MAX_ATTEMPTS}
    if parked:
        print(f"::warning::{len(parked)} pairs parked after {MAX_ATTEMPTS} rejections (see "
              f"news/translations/_rejected.json; --retry-parked tries them again): {sorted(parked)[:10]}")
    if left:
        by_lang = Counter(lang for lang, _ in left)
        print(f"INCOMPLETE: {len(left)} pairs without a fresh translation: {dict(sorted(by_lang.items()))}")
        return 1
    print(f"complete: every item translated into {len(langs)} languages")
    return 0


def cmd_publish(args) -> int:
    """Publish-time step: every missing or stale pair of the feed is translated into all languages.

    Few pairs (new items) go through the synchronous API and are ready when this returns; more than
    --max-sync pairs go through a batch that this command waits for (the batch id lives only in
    var/translate/pending.json, so use --mode sync where var/ does not survive, as in CI). Exit 1
    while any pair is missing, 2 if the API could not be used. Whatever happens, the derived bundles
    of every language are rebuilt from the records on disk before returning, so a failed run never
    leaves records and bundles disagreeing.
    """
    corpus = items()
    langs = args.lang or list(LANGS)
    if args.retry_parked and parked_path().is_file():
        write_json(parked_path(), {})
    pairs = missing_pairs(langs, corpus, args.only, args.since)
    capped = bool(args.max_pairs) and len(pairs) > args.max_pairs
    if capped:
        # Newest items first; the rest (e.g. after a mass English edit) continues on the next run.
        pairs = newest_first(pairs)[: args.max_pairs]
    if args.dry_run:
        print(json.dumps(estimate(pairs, corpus)))
        return 0
    code = 0
    try:
        if pairs:
            run = Run(corpus)
            mode = args.mode if args.mode != "auto" else ("sync" if len(pairs) <= args.max_sync else "batch")
            print(f"{len(pairs)} pairs to translate ({mode})")
            if mode == "sync":
                translate_sync(pairs, corpus, run)
                code = run.finish(STATE / "publish.result.json")
                if any(not f.get("attempt", True) for f in run.failed):
                    code = 2
            else:
                submit_batch(pairs, corpus)
                code = collect_pending(args, corpus)
        elif pending_batches():
            code = collect_pending(args, corpus)
    except ApiError as e:
        print(e)
        code = 2
    finally:
        rebuild_bundles(langs, corpus)
    if capped:
        print(f"CAPPED at {args.max_pairs} pairs: {len(missing_pairs(langs, corpus, args.only, args.since))} "
              "pairs are left for the next run")
        gap = 0
    else:
        gap = report_gap(langs, corpus, args.since) if not args.only else 0
    return code if code == 2 else (1 if code or gap else 0)


def cmd_backfill(args) -> int:
    """Translate only the missing or stale pairs through batches, chunk by chunk, resumably.

    Safe to interrupt and to rerun: a submitted batch is recorded in var/translate/pending.json and is
    collected first on the next run; the selection of pairs reads the records on disk. If a whole
    chunk comes back rejected the run stops (cost guard); the order is deterministic, so the next run
    meets the same chunk first: fix the cause, or rejected pairs park after MAX_ATTEMPTS tries.
    """
    corpus = items()
    langs = args.lang or list(LANGS)
    if args.retry_parked and parked_path().is_file():
        write_json(parked_path(), {})
    if args.dry_run:
        pairs = missing_pairs(langs, corpus)
        print(json.dumps({**estimate(pairs, corpus), "by_lang": dict(sorted(Counter(l for l, _ in pairs).items()))}))
        return 0
    try:
        return backfill_loop(args, corpus, langs)
    except ApiError as e:
        print(e)
        return 2
    finally:
        rebuild_bundles(langs, items())


def backfill_loop(args, corpus: dict[str, dict], langs) -> int:
    code = collect_pending(args, corpus)
    if code == 2:
        return 2
    corpus = items()
    pairs = missing_pairs(langs, corpus)
    while pairs:
        chunk = pairs[: args.chunk]
        print(f"submitting {len(chunk)} of {len(pairs)} pairs")
        submit_batch(chunk, corpus)
        code = collect_pending(args, corpus) or code
        if code == 2:
            return 2
        left = missing_pairs(langs, corpus)
        if len(left) >= len(pairs):  # nothing was accepted: stop instead of paying for the same failure
            break
        pairs = left
    gap = report_gap(langs, corpus)
    return 1 if code or gap else 0


def cmd_plan(args) -> int:
    corpus = items()
    for lang in args.lang or list(LANGS):
        p = plan(lang, corpus)
        print(f"{lang}: missing {len(p['missing'])}, stale {len(p['stale'])}, "
              f"fresh {len(p['fresh'])}, orphan {len(p['orphan'])}")
    return 0


def cmd_submit(args) -> int:
    corpus = items()
    STATE.mkdir(parents=True, exist_ok=True)
    requests, manifest = [], {}
    for lang in args.lang:
        p = plan(lang, corpus)
        todo = args.only or (p["missing"] + p["stale"])
        if args.limit:
            todo = todo[: args.limit]
        for item_id in todo:
            if item_id not in corpus:
                print(f"unknown item {item_id}")
                return 1
            fields = source_fields(corpus[item_id])
            if not fields:
                continue
            cid = f"{lang}-{item_id}"
            manifest[cid] = {"lang": lang, "id": item_id, "sha": source_hash(fields)}
            requests.append({"custom_id": cid, "params": {
                "model": MODEL, "max_tokens": MAX_TOKENS,
                "system": system_prompt(lang),
                "messages": [{"role": "user", "content": json.dumps(fields, ensure_ascii=False, indent=1)}],
            }})
    if not requests:
        print("nothing to translate")
        return 0
    batch = api("POST", API, {"requests": requests})
    (STATE / f"{batch['id']}.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"submitted {batch['id']}: {len(requests)} requests")
    return 0


def cmd_status(args) -> int:
    b = api("GET", f"{API}/{args.batch}")
    print(json.dumps({k: b.get(k) for k in ("id", "processing_status", "request_counts", "ended_at")}))
    return 0


def cmd_collect(args) -> int:
    manifest = json.loads((STATE / f"{args.batch}.json").read_text(encoding="utf-8"))
    b = api("GET", f"{API}/{args.batch}")
    if b["processing_status"] != "ended":
        print(f"batch {args.batch} is {b['processing_status']}: not collected")
        return 2
    raw = api("GET", b["results_url"])
    run = Run(items())
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        job = manifest.get(r["custom_id"])
        if job is None:
            continue
        text = None
        try:
            res = r["result"]
            if res["type"] != "succeeded":
                raise ValueError(f"request {res['type']}")
            msg = res["message"]
            if msg.get("stop_reason") != "end_turn":
                raise ValueError(f"stop_reason {msg.get('stop_reason')}")
            text = "".join(c.get("text", "") for c in msg["content"])
            try:
                answer = parse_answer(text)
            except json.JSONDecodeError as e:
                raise ValueError(f"answer is not JSON: {e}") from None
        except (ValueError, KeyError) as e:
            run.fail(job["lang"], job["id"], str(e), text)
            continue
        run.accept(job["lang"], job["id"], job["sha"], answer, msg.get("model", MODEL), text)
    return run.finish(STATE / f"{args.batch}.result.json")


class Run:
    """Accepts answers for one run: every answer passes check_translation before it is written."""

    def __init__(self, corpus: dict[str, dict]):
        self.corpus = corpus
        self.ok = 0
        self.failed: list[dict] = []
        self.langs: set[str] = set()
        self.accepted: list[tuple[str, str]] = []

    def accept(self, lang: str, item_id: str, sha: str, answer, model: str, raw: str | None = None) -> None:
        try:
            if item_id not in self.corpus:
                raise ValueError("item no longer in the feed")
            source = source_fields(self.corpus[item_id])
            if source_hash(source) != sha:
                raise ValueError("English source changed since the job was made")
            fields = check_translation(lang, source, answer)
        except ValueError as e:
            self.fail(lang, item_id, str(e), raw if raw is not None else json.dumps(answer, ensure_ascii=False))
            return
        write_json(record_path(lang, item_id), {
            "id": item_id, "lang": lang, "translation": "machine", "model": model,
            "translated_at": dt.date.today().isoformat(), "source_sha256": sha, **fields,
        })
        self.langs.add(lang)
        self.accepted.append((lang, item_id))
        self.ok += 1

    def fail(self, lang: str, item_id: str, reason: str, raw: str | None = None, attempt: bool = True) -> None:
        """`attempt` False = the API was unusable, not the answer rejected: not counted towards parking."""
        self.failed.append({"lang": lang, "id": item_id, "reason": reason, "attempt": attempt})
        if raw is not None:
            rejected = STATE / "rejected" / lang / f"{item_id}.txt"
            rejected.parent.mkdir(parents=True, exist_ok=True)
            rejected.write_text(raw, encoding="utf-8")

    def park(self) -> None:
        """Count rejected attempts per pair for the current English text; forget pairs that succeeded."""
        parked = load_parked()
        before = json.dumps(parked, sort_keys=True)
        for lang, item_id in self.accepted:
            parked.pop(f"{lang}/{item_id}", None)
        for f in self.failed:
            if not f["attempt"] or f["id"] not in self.corpus:
                continue
            sha = source_hash(source_fields(self.corpus[f["id"]]))
            entry = parked.get(f"{f['lang']}/{f['id']}")
            attempts = entry["attempts"] + 1 if entry and entry.get("sha") == sha else 1
            parked[f"{f['lang']}/{f['id']}"] = {"sha": sha, "attempts": attempts, "reason": f["reason"][:200]}
        if json.dumps(parked, sort_keys=True) != before:
            write_json(parked_path(), parked)

    def finish(self, report: Path) -> int:
        for lang in sorted(self.langs):
            bundle(lang, self.corpus)
        self.park()
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"written": self.ok, "failed": self.failed}, indent=1, ensure_ascii=False),
                          encoding="utf-8")
        print(f"written {self.ok}, failed {len(self.failed)} (details: {report})")
        for f in self.failed[:20]:
            print(f"  FAIL {f['lang']} {f['id']}: {f['reason']}")
        return 1 if self.failed else 0


def cmd_jobs(args) -> int:
    """Write translation jobs as files, for a translator that is not the Batches API.

    Each <lang>-NNN.json holds the instructions and id -> English fields; the translator writes
    <lang>-NNN.answer.json with id -> translated fields, and `ingest` checks and stores them.
    """
    corpus = items()
    folder = Path(args.out)
    folder.mkdir(parents=True, exist_ok=True)
    manifest, count = {}, 0
    for lang in args.lang:
        p = plan(lang, corpus)
        todo = args.only or (p["missing"] + p["stale"])
        todo = [i for i in todo if i in corpus and source_fields(corpus[i])]
        for n in range(0, len(todo), args.size):
            chunk = {i: source_fields(corpus[i]) for i in todo[n:n + args.size]}
            name = f"{lang}-{n // args.size:03d}"
            write_json(folder / f"{name}.json", {
                "lang": lang, "instructions": system_prompt(lang), "items": chunk})
            manifest[name] = {"lang": lang, "sha": {i: source_hash(f) for i, f in chunk.items()}}
            count += len(chunk)
    write_json(folder / "manifest.json", manifest)
    print(f"{len(manifest)} jobs, {count} items in {folder}")
    return 0


def cmd_ingest(args) -> int:
    folder = Path(args.folder)
    manifest = load_json(folder / "manifest.json")
    run = Run(items())
    for name, job in sorted(manifest.items()):
        answer_path = folder / f"{name}.answer.json"
        try:
            answers = load_json(answer_path) if answer_path.is_file() else None
        except json.JSONDecodeError as e:
            answers = None
            print(f"{name}: answer file is not JSON: {e}")
        for item_id, sha in job["sha"].items():
            if not isinstance(answers, dict) or item_id not in answers:
                run.fail(job["lang"], item_id, "no answer")
                continue
            run.accept(job["lang"], item_id, sha, answers[item_id], args.model)
    return run.finish(folder / "result.json")


def cmd_bundle(args) -> int:
    corpus = items()
    for lang in args.lang or sorted(LANGS):
        if (OUT / lang).is_dir():
            print(f"{lang}: {bundle(lang, corpus)} items")
    return 0


def incomplete(corpus: dict[str, dict], since: str | None) -> list[str]:
    """The publish gate: items (published on/after `since`, default all) lacking a fresh record in any language."""
    return [f"{lang}/{item_id}: no fresh translation" for lang, item_id in missing_pairs(list(LANGS), corpus, since=since)]


def cmd_check(args) -> int:
    """Records valid, derived files current. Runs offline; for CI."""
    corpus = items()
    errors = []
    for lang_dir in sorted(p for p in OUT.iterdir() if p.is_dir()) if OUT.is_dir() else []:
        lang = lang_dir.name
        if lang not in LANGS:
            errors.append(f"{lang}: not a site language")
            continue
        have = records(lang)
        for item_id, rec in have.items():
            errors += [f"{lang}/{item_id}: {e}" for e in validate_record(lang, item_id, rec)]
        expected = {k: {f: v[f] for f in FIELDS if isinstance(v.get(f), str) and v[f]}
                    for k, v in have.items() if k in corpus}
        bundle_path = OUT / f"{lang}.json"
        if not bundle_path.is_file() or load_json(bundle_path) != expected:
            errors.append(f"{lang}.json is not current: run `bundle --lang {lang}`")
        index_path = lang_dir / "_index.json"
        if not index_path.is_file() or set(load_json(index_path)) != set(expected):
            errors.append(f"{lang}/_index.json is not current: run `bundle --lang {lang}`")
    if getattr(args, "complete", False):
        errors += incomplete(corpus, args.since)
    for e in errors[:50]:
        print(f"  {e}")
    print(f"translations: {'invalid' if errors else 'valid'} ({len(errors)} errors)")
    return 1 if errors else 0


def cmd_import_legacy(args) -> int:
    """Bring in the interim overlay the site kept (id -> title/summary/research_notes).

    Its source text is unknown, so each record is marked stale (source_sha256 "legacy"): it is
    served until `submit` replaces it with a checked translation of the current English.
    """
    corpus = items()
    data = load_json(Path(args.path))
    lang = args.lang[0]
    added = 0
    for item_id, fields in data.items():
        if item_id not in corpus or record_path(lang, item_id).exists():
            continue
        clean = {k: v.strip() for k, v in fields.items() if k in FIELDS and isinstance(v, str) and v.strip()}
        if "title" not in clean:
            continue
        write_json(record_path(lang, item_id), {
            "id": item_id, "lang": lang, "translation": "machine", "model": "legacy-web-overlay",
            "translated_at": None, "source_sha256": LEGACY, **clean,
        })
        added += 1
    bundle(lang, corpus)
    print(f"{lang}: imported {added} legacy records")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("plan")
    s.add_argument("--lang", action="append", choices=sorted(LANGS))
    s = sub.add_parser("submit")
    s.add_argument("--lang", action="append", choices=sorted(LANGS), required=True)
    s.add_argument("--limit", type=int)
    s.add_argument("--only", nargs="*")
    for name in ("publish", "backfill"):
        s = sub.add_parser(name)
        s.add_argument("--lang", action="append", choices=sorted(LANGS), help="default: all languages")
        s.add_argument("--retry-parked", action="store_true", help="forget pairs parked after repeated rejections")
        s.add_argument("--dry-run", action="store_true", help="count pairs and estimate the cost; no API call")
        s.add_argument("--poll", type=int, default=60, help="seconds between batch status checks")
        s.add_argument("--timeout", type=int, default=6 * 3600, help="seconds to wait for one batch")
        if name == "publish":
            s.add_argument("--only", nargs="*", help="item ids (default: every item with a gap)")
            s.add_argument("--since", help="only items published on or after this day (YYYY-MM-DD)")
            s.add_argument("--mode", choices=("auto", "sync", "batch"), default="auto")
            s.add_argument("--max-pairs", type=int, help="translate at most this many pairs per run, newest items first")
            s.add_argument("--max-sync", type=int, default=120,
                           help="auto mode: at most this many pairs go through the synchronous API")
        else:
            s.add_argument("--chunk", type=int, default=1000, help="requests per batch")
    for name in ("status", "collect"):
        sub.add_parser(name).add_argument("batch")
    s = sub.add_parser("jobs")
    s.add_argument("--lang", action="append", choices=sorted(LANGS), required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--size", type=int, default=10)
    s.add_argument("--only", nargs="*")
    s = sub.add_parser("ingest")
    s.add_argument("folder")
    s.add_argument("--model", required=True)
    sub.add_parser("bundle").add_argument("--lang", action="append", choices=sorted(LANGS))
    s = sub.add_parser("check")
    s.add_argument("--complete", action="store_true", help="also fail when an item lacks a fresh translation")
    s.add_argument("--since", help="with --complete: only items published on or after this day (YYYY-MM-DD)")
    s = sub.add_parser("import-legacy")
    s.add_argument("path")
    s.add_argument("--lang", action="append", choices=sorted(LANGS), required=True)
    args = ap.parse_args(argv)
    try:
        return run_command(args)
    except ApiError as e:
        print(e)
        return 2


def run_command(args) -> int:
    return {"plan": cmd_plan, "submit": cmd_submit, "status": cmd_status, "collect": cmd_collect,
            "jobs": cmd_jobs, "ingest": cmd_ingest, "publish": cmd_publish, "backfill": cmd_backfill,
            "bundle": cmd_bundle, "check": cmd_check, "import-legacy": cmd_import_legacy}[args.cmd](args)


if __name__ == "__main__":
    raise SystemExit(main())
