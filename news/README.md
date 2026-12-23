# `news/` — content feed for diffusion.love

Curated AI/ML project news in a uniform JSON format. One file per news item,
plus reverse-lookup indexes. Designed for any consumer to ingest without
scanning every item: faceted search, project pages, "more like this", RSS.

## Layout

```
news/
├── README.md             # this file
├── _meta.json            # schema_version + generated_at + counts
├── _index.json           # array of lightweight item projections (date desc)
├── _tags.json            # tag (string) → [news_id, ...]
├── _categories.json      # category → [news_id, ...]
├── _years.json           # year → [news_id, ...]
├── _projects.json        # family_slug → project history + explicit development threads
├── _organizations.json   # organization_slug → company news + owned projects
├── _aliases.json         # canonical_family ← [slug_aliases, ...]
├── all.json              # full bundle: { schema_version, total, records: [...] }
├── _tasks.json           # { schema, model, total, items: { news_id: [task, ...] } }, see below
├── _community.json       # derived: { schema, total, works: [...] } of community/, newest first
├── _published.json       # derived from git history: publish day, change day, per-language change day
├── community/
│   └── cw-{slug}.json         # one community work (workflow, node pack, LoRA), see below
├── items/
│   └── n-{10-char-hex}.json   # one file per news, schema v1.2-v1.4
├── project-identity/
│   └── {family_slug}.json     # reviewed name, developer and description of a project, see below
└── translations/              # machine translations of the English text (see below)
    ├── {lang}.json            # derived bundle: id → {title, summary, research_notes, evolution_summary}
    └── {lang}/
        ├── _index.json        # derived: id → {title, translated_at, fresh}
        └── n-{10-char-hex}.json   # one record per item and language
```

### Tasks

`_tasks.json` (`diffusion-love/news-tasks/1`) says what a reader would use the announced thing for:
`generate`, `edit`, `upscale`, `video`, `train`, `control`, `animation`, `audio`, `speed`, `3d`. The
news pipeline's model names the tasks from the item's title and summary, so an entry can be wrong; an
empty list means "asked, no task". An item that is not listed has not been asked yet. The file is not
built by `scripts/build_news.py` and never changes an item.

### Community works

A community work is something people outside the vendors made and published: a ComfyUI workflow,
a node pack, a LoRA. Format `diffusion-love/community-work/1` (V2 of the pipeline's
`docs/community-works-links.md`): `id`, `title`, `kind`, `author{name, profile}`, `published_at`
(the work's own date), `summary`, `links[{kind, url, is_primary, label}]` with exactly one primary
source, and `tags{purpose, works_with}`. `purpose` names what the work is for (a feed category and
the pipeline's task words, such as `generate-video` or `upscale`); `works_with` names feed tags,
`family:<slug>` first, and is the only link between a work and news: the site shows a work with
the newest news of those tags. A work that exists only in a Telegram channel links its public post
(`https://t.me/<channel>/<post>`); private chats, invite links and tracking parameters are refused.
`scripts/build_news.py` validates every record and writes `_community.json`; `_meta.json`
`counts.community` says how many there are.

### Project identity

`_projects.json` builds each project from its news items. Who makes a project and what it is
come only from the project's own items: an item whose base model belongs to the same family
(a LoRA or fine-tune of LTX, say) never names the family's developer, description or homepage.
A display name of the form `<name>: <thread slug>` (an article title) is cut back to `<name>`.

`project-identity/{family_slug}.json` is the reviewed identity of one project and wins over the
items: `display` (the project's name, without `: `), `developer{display, slug}`, `summary` (what
the project is and who makes it, 40-600 characters, never one release) and `sources` (HTTPS pages
the facts come from). `scripts/build_news.py` refuses a file whose slug has no items.

### Translations

The items are written in English. `translations/` holds machine translations into the site's
other languages (all twelve non-English locales of the site: `ru`, `sr`, `es`, `pt-BR`, `de`,
`id`, `it`, `fr`, `ja`, `pl`, `zh-CN`, `ko`), made by `scripts/translate_items.py` with the
Anthropic API (`claude-haiku-5-5`). Serbian is written in Latin script, Portuguese is Brazilian,
Chinese is Simplified; the checks refuse Cyrillic Serbian. Only `title`, `summary`,
`research_notes` and `evolution.summary` (stored as `evolution_summary`) are translated; every
other field is read from the English item. Each record carries `translation: "machine"`, the
`model`, `translated_at` and `source_sha256` — the SHA-256 of the English fields it was made
from (`"legacy"` for the interim overlay the site used to keep). A record whose hash no longer
matches the item is stale: it is still served, `_index.json` marks it `fresh: false`, and the
next `submit` replaces it. A translation is written only if URLs, inline code and model/version
names survived unchanged. `tests/test_translate_items.py` checks the records and that both
derived files are current.

#### Translation is part of publishing

An item is not finished until it exists in all twelve languages. The `translate` job of
`.github/workflows/news-contract.yml` runs after every push to main (and on the daily schedule):

1. `translate_items.py publish --mode sync --since 2026-12-06` translates every missing pair of
   items published from that day on, and every stale pair of any item (an English edit changes the
   source hash, so an edited old item is re-translated too). The synchronous Messages API is used
   in CI because a runner keeps no state: a batch id would be lost when the job ends. The derived
   bundles are rebuilt even when the API fails midway, so records and bundles never disagree.
   Exit 1 while a pair is missing, 2 if the API cannot be used (missing key, refused, unreachable).
2. Only `news/translations/` is committed. The job resets to the current main, puts the files
   back, rebuilds every derived file, runs the unit tests and the `--check` steps, and pushes
   (3 attempts), so a race with the next approval commit cannot lose paid translations. A pushed
   commit starts no workflow run (GITHUB_TOKEN), which is why the checks run inside the job.
3. `translate_items.py check --complete --since 2026-12-06` fails the run if an item published from
   that day on lacks a fresh translation in any language.

A translation failure never blocks the feed: the validate job has already committed the feed
indexes, and the next run catches up. The key is the repository secret `ANTHROPIC_API_KEY`;
without it the job is red ("not checked", exit 2), never silently green.

A pair whose answer is rejected by the checks three times for the same English text is parked in
`news/translations/_rejected.json` (reason included) and is no longer re-sent or counted by the
gate; the warning is printed on every run. An English edit un-parks it, or run
`publish --retry-parked`. The rejected raw answers are uploaded as the `translate-state` artifact.

Single writer: this job owns `news/translations/`. The pipeline's own six-language flow
(`translations/live-*` branches) must be switched off or limited to `--lang` values this job does
not cover; otherwise both pay for the same new items and their derived `<lang>.json` bundles
conflict (they are derived: resolve by `translate_items.py bundle`).

#### Backfill of the older items

```
py -3 scripts/translate_items.py backfill --dry-run   # pairs, tokens and the cost estimate; no API call
py -3 scripts/translate_items.py backfill             # needs ANTHROPIC_API_KEY
```

`backfill` translates only the missing or stale pairs, through Message Batches in chunks of
`--chunk` requests (default 1000), and waits for each. Run it on a machine that keeps `var/`, not in
CI. It is idempotent and resumable: submitted batches are recorded in `var/translate/pending.json`
and collected first on the next run, and the pairs to send are always recomputed from the records
on disk. If a whole chunk is rejected it stops (cost guard) and the next run meets the same chunk. A pair that fails the checks is
kept under `var/translate/rejected/` and retried by the next run. When it has finished, drop
`--since` from both steps of the `translate` job so older items are gated too.

## Item schema (v1.4)

Each item is **self-contained** — a consumer can render one file without
additional context. IDs are opaque hashes; nothing in the item reveals where
the news was originally surfaced.

| Field | Purpose |
|---|---|
| `schema_version` | `"1.2"`, `"1.3"`, or `"1.4"` — version pin |
| `id` | Opaque identifier, `n-{10-char-hex}` |
| `entry_type` | `project` / `news` / `paper` / `opinion` / `misc` |
| `category` | One of 11 fixed categories (`vlm`, `diffusion-image`, etc.) |
| `lang` | `"en"` |
| `title`, `summary`, `research_notes` | English content |
| `project` | Family / model / adaptation hierarchy (see below) |
| `organization` | Reviewed company/owner identity, or `null` |
| `development` | Project/company scope, named thread, reviewed predecessor IDs |
| `knowledge` | Knowledge Space article, immutable Markdown and Agent Brief URL |
| `tags` | Flat string array — search and tag-cloud friendly |
| `facets` | Structured object — faceted filter UI friendly |
| `links` | Typed link array — only project resources (code, weights, demo, paper, …) |
| `evolution` | Timeline: summary, latest_version, related_ids |
| `lifecycle_event` | Typed, dated project event used in derived timelines |
| `claims` | Evidence-bearing public claims with explicit verification status |
| `media` | `has_image`, `has_video` |
| `source` | `posted_at` (ISO date) + `excerpt` (English) + optional `permalink`, the anchor post `https://t.me/GreenNeuralRobots/<id>` — nothing more |
| `_meta` | Pipeline timestamps + model used |

### Project hierarchy (family / model / adaptation)

```
family       (e.g. FLUX)
  └─ model   (e.g. FLUX.2-dev)
       └─ adaptation (e.g. LoRA, ControlNet, fine-tune)
```

Schema fields:
- `project.family_slug` / `project.family_display`
- `project.model_slug` / `project.model_display`
- `project.adaptation` → `null` OR `{type, purpose, base_model_slug}`

Schema 1.4 keeps the complete legacy project shape. A company-only record uses
an anonymous project object and a non-null `organization`; an independent
project may use `organization: null`.

### Development graph

`development.scope` is exactly `project` or `organization`. `thread_slug`
groups a named line of work and `predecessor_ids` contains only reviewed,
strictly earlier news in that same subject/thread. Missing, forward,
cross-subject and cross-thread edges fail the build.

Legacy 1.2/1.3 items retain their chronological project history and are not
assigned semantic threads by title, tag or embedding similarity.

### Knowledge Space bridge

Every 1.4 item includes one `knowledge` object with:

- `article_url` — stable rendered page on `happyin.space`
- `source_url` — Markdown pinned to a full `knowledge-space` Git commit
- `agent_context_url` — the article's public `#agent-brief` section

The public feed still rejects every nested key named `prompt`; a reviewed
Agent Brief URL does not expose internal provider prompts or transcripts.

### Link `kind` enum

`code`, `weights`, `weights-collection`, `dataset`, `demo`, `paper`, `colab`,
`video`, `community`, `civitai`, `apple-store`, `play-store`, `reference`,
`attachment`, `vendor-page`, `blog`, `cookbook`, `project-page`, `other`.

### Adaptation `type` enum

`lora`, `controlnet`, `ip-adapter`, `dreambooth`, `textual-inversion`,
`fine-tune`, `checkpoint-merge`, `hypernetwork`.

## Cross-linking primitives

Each item exposes four orthogonal ways to find related items:

1. **By project family** — `project.family_slug`. Lookup: `_projects.json[slug].news_ids`.
2. **By tag** — `tags[]` overlap. Lookup: `_tags.json[tag]`.
3. **By explicit timeline** — `evolution.related_ids` is a curated list of
   sibling-family items.
4. **By reviewed development** — schema 1.4 `development.predecessor_ids`
   forms a checked continuation graph inside one project/company thread.

A consumer can build a project page by joining `_projects.json[family_slug]`
with each `items/{id}.json` in the `news_ids` array — no extra parsing needed.

## Namespaced tags

Hierarchical filtering uses namespaced tags alongside flat tags:

- `family:flux` — all FLUX-related items (any model, any adaptation)
- `model:flux-2-dev` — specific model
- `adaptation:lora` — all LoRAs across the catalog
- `lora-for:flux-2-dev` — LoRAs targeting one model

Combined with `facets.projects` / `facets.models` / `facets.adaptations` arrays
for faceted UI sidebars.

## Indexes

All indexes are **derived data** — regenerable from `items/`. Sorted
deterministically (date desc, id desc) so file diffs stay clean.

### `_meta.json`
```json
{
  "schema_version": "1.4",
  "site": "diffusion.love",
  "generated_at": "2026-...",
  "counts": { "items": N, "tags": N, "categories": N, "years": N, "projects": N, "organizations": N }
}
```

### `_published.json` (publish and change days)
`{ "schema": "published-v1", "items": { "<id>": { "published", "modified", "locales": { "<lang>" } } } }`,
all `YYYY-MM-DD` UTC. Built by `scripts/build_published.py` from main's first-parent history:
`published` = the commit that added the item, `modified` = the last change of its text (title,
summary, research notes; new tags and links do not count), `locales[lang]` = the later of `modified`
and the last change of that translation's text. The item's own date stays
`source.posted_at`; these days drive the sitemap `lastmod` and keep backfilled news (posted long
before it was published) out of the Atom feed of fresh news.

### `_index.json` (master list)
Array of lightweight projections: `id, date, title, category, entry_type,
project (family_slug), version, tags (top 8), primary_link, has_image, has_video`.
Suitable for "latest news" listing UI without loading every item.

### `_tags.json`
```json
{ "flux": ["n-abc...", ...], "vlm": ["n-def...", ...], ... }
```

### `_projects.json`
```json
{
  "flux": {
    "family_slug": "flux",
    "family_display": "FLUX",
    "vendor": null,
    "origin_region": "us",
    "license": "open-non-commercial",
    "categories": ["diffusion-image"],
    "post_count": 14,
    "first_seen": "2024-08-...", "last_seen": "2026-...",
    "latest_version": "FLUX.2",
    "latest_evolution": "...narrative...",
    "news_ids": ["n-...", ...],
    "versions_timeline": [
      { "version": "2.0", "date": "2026-...", "news_id": "...", "title": "...", "primary_link": "..." }
    ],
    "features": ["edit", "controlnet"],
    "formats": ["github", "huggingface"],
    "platforms": ["comfyui"],
    "base_models": []
  }
}
```

Single index supports project page rendering, version timelines, vendor
listings, "all FLUX news" queries, related-project navigation.

For schema 1.4 projects, `organization` identifies the reviewed owner and
`development_threads[]` lists each explicit branch with stable news IDs. These
fields are omitted when no 1.4 item supplies them, keeping legacy aggregates
byte-stable apart from the new feed envelope.

### `_organizations.json`

```json
{
  "happyin": {
    "slug": "happyin",
    "display": "Happyin",
    "homepage": "https://happyin.app/",
    "project_slugs": ["happyin-space"],
    "news_ids": ["n-..."],
    "direct_news_ids": ["n-..."],
    "development_threads": []
  }
}
```

`news_ids` includes every reviewed item carrying the organization identity;
`direct_news_ids` contains only organization-scoped development. Project
ownership is joined only through explicit 1.4 records.

### Aggregation guarantees

For a project page, `family_display` is the sole non-null source display on the
latest `source.posted_at` date. Distinct values on any one date fail the build:
they are an ambiguous identity/model classification, never a rename resolved by
an opaque ID. `family_display_variants` retains display history across distinct
dates with contributing news IDs; the slug `aliases` field remains reserved for
canonical slug aliases.

Repeated project-link URLs must have identical non-null shared metadata
(`kind`, `host`, `lang`, and `status`) or the build fails. A project-link
`is_primary` means primary in at least one linked news item, and `verified_at`
is the latest public verification timestamp. When either varies by news item,
`occurrences` preserves the exact per-item values so aggregation loses no
context.

## How to fetch

The repo is public. Consume the JSON via:

- **jsDelivr CDN** (recommended, edge-cached; replace `FULL_SHA` with the
  producer commit resolved once per client bootstrap):
  ```
  https://cdn.jsdelivr.net/gh/AnastasiyaW/diffusion-love-news@FULL_SHA/news/_index.json
  https://cdn.jsdelivr.net/gh/AnastasiyaW/diffusion-love-news@FULL_SHA/news/items/n-{hex}.json
  ```
- **GitHub raw** (release verification, also pin a full SHA):
  ```
  https://raw.githubusercontent.com/AnastasiyaW/diffusion-love-news/FULL_SHA/news/...
  ```

Cache busting: replace `@main` with a commit hash (`@sha-12chars`) to pin a snapshot.
After every validated push to `main`, CI asks jsDelivr to purge changed public
JSON plus the eight generated discovery files. CDN propagation is still
eventual; the commit-addressed URL is the immutable release proof.

## Update cadence

Updates land as new git commits whenever the upstream pipeline ships fresh items.
Subscribe to commit feed: `https://github.com/AnastasiyaW/diffusion-love-news/commits.atom`

## License

Content is curated AI/ML project metadata; project facts and URLs are factual
references. See `LICENSE` for terms.
