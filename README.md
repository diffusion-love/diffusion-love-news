# diffusion-love-news

Public content feed for [diffusion.love](https://diffusion.love).

Curated AI/ML project news in a uniform JSON format. One file per news item,
plus reverse-lookup indexes. Designed to be consumed by the site, by knowledge
bases, by RSS aggregators, by anything that wants structured project news
without scraping.

## What's here

Everything lives under [`news/`](./news/). Read [`news/README.md`](./news/README.md)
for the full schema, layout, and consumption patterns.

Quick summary:
- `news/items/n-{hex}.json` — one self-contained item per file (schema v1.2-v1.4)
- `news/_index.json`, `news/_tags.json`, `news/_projects.json`,
  `news/_organizations.json`, etc — derived
  reverse-lookup indexes
- `news/all.json` — full bundle for batch consumers
- `news/head.json` (newest 60 cards, `_index.json` order), `news/cards.json` (all cards, no article body),
  `news/translations/<lang>/head.json` and `cards.json` (title/summary level, one language): small views the
  site loads first, built by `scripts/build_views.py` (called from `build_news.py` and `translate_items.py`)

## How to use

Fetch via jsDelivr CDN (edge-cached, fast):

```
https://cdn.jsdelivr.net/gh/AnastasiyaW/diffusion-love-news@main/news/_index.json
https://cdn.jsdelivr.net/gh/AnastasiyaW/diffusion-love-news@main/news/items/{id}.json
```

Or directly from GitHub raw:

```
https://raw.githubusercontent.com/AnastasiyaW/diffusion-love-news/main/news/...
```

## R2 mirror

CI mirrors `news/` of every commit on `main` to a private Cloudflare R2 bucket (`diffusion-love-news`) that the
diffusion.love Worker reads (`scripts/publish_r2.py`; a small standard-library S3 client in `scripts/r2_s3.py`).
Layout, content-addressed by git ids:

- `b/<blob-sha1>`: file bytes, gzip, `Content-Encoding: gzip`, immutable
- `t/<tree-sha1>`: `{"<name>": ["blob"|"tree", "<id>"]}` for one directory
- `c/<commit>`: `{sha, tree, published_at, spa}`; `spa` maps the files the site needs at start to blob ids
- `refs/main`: `{sha, published_at}`, moved forward only

Only objects missing from the previously published commit are uploaded. `scripts/gc_r2.py` runs daily and keeps what the
last three days of commits reach. Credentials: `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` (repository
secrets); `publish_r2.py --dry-run --sha HEAD --base HEAD~3` lists objects without touching R2.

## Schema highlights

Each item exposes:
- English-only content (`title`, `summary`, `research_notes`, `source.excerpt`)
- Project hierarchy: family → model → adaptation (LoRA / ControlNet / fine-tune / etc.)
- Typed links to project resources (code, weights, demos, papers — but NEVER
  social media or source feeds)
- Flat + namespaced tags for hierarchical filtering (`family:flux`,
  `model:flux-2`, `adaptation:lora`, `lora-for:flux-2`)
- Faceted metadata for UI sidebars
- Opaque hash IDs (`n-{10hex}`) — no upstream-feed identifier in IDs

## License

See [`LICENSE`](./LICENSE).
