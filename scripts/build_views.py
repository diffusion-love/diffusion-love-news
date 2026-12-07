#!/usr/bin/env python3
"""Derive the small feed views the site loads first from the full aggregates.

The SPA draws its first screen from a handful of kilobytes instead of the 7 MB all.json:

    news/head.json                    newest HEAD_SIZE cards, same order as _index.json
    news/cards.json                   every card (record without the article body)
    news/translations/<lang>/head.json    title/summary-level fields of the head items, one language
    news/translations/<lang>/cards.json   the same for every translated item

A card is a record minus research_notes and the provenance blocks the feed never draws
(_meta, lifecycle_event, knowledge, development, source, claims), links cut to the first
LINKS_KEPT (links_total keeps the real count), plus `date` and `has_research`. The article body
and the full translation stay in items/<id>.json and translations/<lang>/<id>.json.

Pure functions only: scripts/build_news.py writes the feed views and the translation views of
every language that has a bundle (so `build_news.py --check` covers them);
scripts/translate_items.py rewrites one language's views when it rebuilds that bundle. Both load
this file by path, so it imports nothing from its siblings.
"""
from __future__ import annotations

import json
from typing import Any, Iterable

HEAD_SIZE = 60  # the SPA's first DOM page (src/components/feed/views.tsx PAGE)
LINKS_KEPT = 3
CARD_SCHEMA = "diffusion-love/feed-cards/1"
TRANSLATION_SCHEMA = "diffusion-love/translation-cards/1"
# Never drawn by a card, facet, filter or relation; heavy. research_notes is read on "more".
CARD_DROPPED = ("research_notes", "_meta", "lifecycle_event", "knowledge", "development", "source", "claims")
TRANSLATION_FIELDS = ("title", "summary", "evolution_summary")
FEED_VIEW_NAMES = ("head.json", "cards.json")
TRANSLATION_VIEW_NAMES = ("head.json", "cards.json")


ROW_KEYS = ("cards", "items")


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def dumps(value: dict[str, Any]) -> bytes:
    """Compact and deterministic, one card per line.

    A single-line view turned every translation commit into a rewrite of the whole file
    (2026-12-07: 7.5M characters for six translated items, over the public pre-push scan limit).
    The row collection must be the last key, so the parsed document keeps its key order.
    """
    key = next(k for k in ROW_KEYS if k in value)
    if list(value)[-1] != key:
        raise ValueError(f"view rows {key!r} must be the last key")
    rows = value[key]
    head = _compact({k: v for k, v in value.items() if k != key})[:-1]
    if isinstance(rows, dict):
        body, opening, closing = ",\n".join(f"{_compact(k)}:{_compact(v)}" for k, v in rows.items()), "{", "}"
    else:
        body, opening, closing = ",\n".join(_compact(r) for r in rows), "[", "]"
    joiner = "," if len(head) > 1 else ""
    return f"{head}{joiner}{_compact(key)}:{opening}\n{body}\n{closing}}}\n".encode("utf-8")


def order_key(record: dict[str, Any]) -> tuple[str, str]:
    return (record.get("source") or {}).get("posted_at", ""), record["id"]


def ordered_ids(records: Iterable[dict[str, Any]]) -> list[str]:
    """Feed order: newest post first, id descending on ties (same as build_news chronological_key)."""
    return [r["id"] for r in sorted(records, key=order_key, reverse=True)]


def card(record: dict[str, Any]) -> dict[str, Any]:
    out = {k: v for k, v in record.items() if k not in CARD_DROPPED}
    links = record.get("links") or []
    out["links"] = links[:LINKS_KEPT]
    out["links_total"] = len(links)
    out["date"] = record["source"]["posted_at"]
    out["has_research"] = bool((record.get("research_notes") or "").strip())
    return out


def feed_views(ordered: list[dict[str, Any]], generated_at: str) -> dict[str, bytes]:
    """`ordered` is the feed in _index.json order (newest first)."""
    cards = [card(r) for r in ordered]

    def view(name: str, rows: list[dict[str, Any]]) -> bytes:
        return dumps({
            "schema": CARD_SCHEMA,
            "view": name,
            "generated_at": generated_at,
            "total": len(cards),
            "count": len(rows),
            "cards": rows,
        })

    return {"head.json": view("head", cards[:HEAD_SIZE]), "cards.json": view("cards", cards)}


def translation_card(fields: dict[str, Any]) -> dict[str, str]:
    return {k: fields[k] for k in TRANSLATION_FIELDS if isinstance(fields.get(k), str) and fields[k]}


def translation_views(lang: str, bundle: dict[str, dict[str, Any]], order: list[str]) -> dict[str, bytes]:
    """`bundle` is translations/<lang>.json (id -> fields); `order` the feed order of every item id.

    The head holds the translations of the first HEAD_SIZE feed items (items without a translation
    are absent, the SPA shows their English text), the cards view every translated item.
    """
    rows = {i: translation_card(bundle[i]) for i in order if i in bundle}
    head_ids = set(order[:HEAD_SIZE])

    def view(name: str, items: dict[str, dict[str, str]]) -> bytes:
        return dumps({"schema": TRANSLATION_SCHEMA, "lang": lang, "view": name, "count": len(items), "items": items})

    return {
        "head.json": view("head", {i: v for i, v in rows.items() if i in head_ids}),
        "cards.json": view("cards", rows),
    }
