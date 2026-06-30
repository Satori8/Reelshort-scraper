<p align="center">
  <img src="https://img.shields.io/badge/python-3.13-3776AB?logo=python" alt="Python 3.13">
  <img src="https://img.shields.io/badge/curl__cffi-0.15.0-00ADD8?logo=python" alt="curl_cffi 0.15.0">
  <img src="https://img.shields.io/badge/pydantic-2.9.0-E92063?logo=pydantic" alt="pydantic 2.9.0">
  <img src="https://img.shields.io/badge/docker-ready-2496ED?logo=docker" alt="Docker">
  <img src="https://img.shields.io/badge/uv-package%20manager-4051B5?logo=python" alt="uv">
  <img src="https://img.shields.io/badge/license-MIT-green" alt="MIT">
</p>

# ReelSort Scraper

Async scraper for all publicly available series on [ReelShort.com](https://www.reelshort.com/movie-genres/all-movies/). Uses the Next.js ISR data route directly — no HTML parsing, no browser automation.

Outputs a clean CSV with series metadata: titles, descriptions, genres, episode counts, and popularity metrics.

## Architecture

```mermaid
graph TD
    A[CLI: python main.py] --> B[reelspy package]
    C[Docker: docker run] --> B
    D[Library: from reelspy import] --> B
    B --> E[curl_cffi AsyncSession]
    E --> F[reelshort.com /_next/data/*.json]
    B --> G[scraper_state.json]
    B --> H[reelshort_series.csv]
    G -.->|resume checkpoint| B
```

## Features

- **Direct JSON API** — scrapes Next.js data routes, not HTML
- **Session resume** — survives IP bans, crashes, Ctrl+C. Every page is checkpointed.
- **Append-mode CSV** — records stream to disk immediately, zero data loss
- **Auto-increment filenames** — fresh runs never overwrite existing output; files are automatically versioned (`file.csv` → `file_1.csv` → `file_2.csv`)
- **Dual interface** — use as standalone CLI script or import as a Python library
- **Deep tag scraping** — `--fetch-tags` revisits individual movie detail pages to extract the full tag set (the listing API may return incomplete tags)
- **Free series by default** — only completely free series are scraped unless `--all-series` is passed
- **Async** — connection pooling, configurable concurrency, retry with backoff
- **Proxy architecture** — per-request proxy support plumbed, rotation ready for future implementation
- **Docker** — single command to run anywhere

## Quick start

### Using uv

```bash
# install deps
uv sync

# full scrape (auto-resume enabled)
uv run python main.py

# quick smoke test (5 pages)
uv run python main.py --max-pages 5

# limit to 100 items with info-level logging
uv run python main.py --max-items 100 --log-level INFO

# proxy (plumbed, rotation not yet implemented):
uv run python main.py --proxies http://proxy:8080 http://proxy2:8080
```

### Using Docker

```bash
# build
docker build -t reelspy .

# run with default settings
docker run --rm -v %cd%/output:/app reelspy

# mount output directory and limit pages
docker run --rm -v %cd%/output:/app reelspy --max-pages 50 -o /app/reelshort.csv
```

### Using as a library

```python
import asyncio
from reelspy import scrape, ScraperConfig

async def main():
    config = ScraperConfig(max_pages=10, proxies=["http://proxy:8080"])
    async for record in scrape(config):
        print(f"{record.title} — {record.num_episodes} episodes")

asyncio.run(main())
```

## CLI reference

| Argument | Default | Description |
|---|---|---|
| `--passes N` | 5 | Number of full scraping passes (mitigates ISR caching drift) |
| `--max-pages N` | 0 (all) | Stop after N pages per pass |
| `--max-items N` | 0 (all) | Stop after N records |
| `--output FILE` | `reelshort_series.csv` | Output CSV path |
| `--proxies URL...` | (none) | Per-request proxy list (plumbed, rotation not implemented) |
| `--delay SEC` | 1.0 | Seconds between page requests |
| `--concurrency N` | 3 | Parallel page fetches |
| `--timeout SEC` | 60 | Request timeout |
| `--retry N` | 3 | Retry attempts on failure |
| `--log-level LEVEL` | INFO | Logging level |
| `--no-resume` | (resume enabled) | Ignore saved state and start fresh |
| `--state-file FILE` | `scraper_state.json` | Session state file path |
| `--all-series` | (disabled) | Scrape all series including paid ones (default: completely free only) |
| `--fetch-tags` | (disabled) | Fetch deep tags from individual movie detail pages (second-stage) |

## Session persistence

Every successfully fetched page updates `scraper_state.json`:

```json
{
  "last_page": 47,
  "total_collected": 564,
  "collected_ids": ["id1", "id2"],
  "current_pass": 1,
  "start_time": "2026-06-29T10:00:00Z",
  "last_activity": "2026-06-29T10:15:30Z"
}
```

On restart with `--resume` (default), the scraper reads the state file, skips already-collected pages, and appends new records to the existing CSV. No duplicate records (dedup by `_id`).

Use `--no-resume` to ignore the saved state and start from scratch. When starting a fresh run (`--no-resume`) and the output files already exist, the scraper **auto-increments** the filenames (e.g., `reelshort_series.csv` → `reelshort_series_1.csv`) to prevent overwriting or corrupting previous data.

## Multi-Pass Scraping (`--passes`)

The ReelShort listing API relies on Next.js Incremental Static Regeneration (ISR) to generate
and cache pages. This means the data set may **drift** during a single pass — new series can be
added or reordered between page fetches, causing offset-based pagination drift.

Consider this scenario:

- **Page 1** returns series A, B, C (indices 1-12).
- **Page 2** returns series D, E, F (indices 13-24).
- Between page 1 and page 2, a new series X is inserted at index 1.
- **Page 2** (after shift) now returns series C, D, E — **series C is duplicated** and **series F is missed**.

Multi-pass scraping mitigates this by running the full scrape multiple times (default: 5 passes).
The deduplication logic (`collected_ids`) ensures no duplicates across passes — only new,
previously unseen series are added on each pass.

### How it works

1. **Pass 1**: Fetches all pages, collecting every series. CSV and state file are written as before.
2. **Passes 2-N**: Each subsequent pass resets the page counter to 1 and re-fetches every page.
   Items already collected (by `_id`) are silently skipped via dedup.
3. **Deduplication**: The `collected_ids` set is persisted in `scraper_state.json` and survives
   across passes, so subsequent passes only add newly-published series missed on pass 1.
4. **Deep enrichment** (if `--fetch-tags` is enabled) runs **only after all passes complete**,
   so tags are enriched on the fullest possible data set.

### Resume behavior

When resuming with state from a multi-pass run:

- If the previous pass was interrupted mid-way, the scraper resumes at the saved page within
  that same pass (`current_pass` and `last_page` in state).
- If the previous pass completed (reached `max_pages` or all available pages), the scraper
  automatically advances to the next pass and starts from page 1.
- After all passes are done, `state.completed` is set to `true`.

### CLI usage

```bash
# Run 10 passes instead of the default 5
python main.py --passes 10

# Run a single pass (disable multi-pass)
python main.py --passes 1

# Combine with max-pages for a quick multi-pass smoke test
python main.py --passes 3 --max-pages 5
```

## Output format

CSV with UTF-8 encoding, semicolon-delimited (`;`), quoted fields:

| Column | Source | Description |
|---|---|---|
| `title` | API `book_title` | Series title |
| `url` | `https://www.reelshort.com/movie/{slug}-{_id}` | Deep link to the series detail page |
| `cover_image_url` | API `book_pic` | Cover image HTTPS URL |
| `description` | API `special_desc` | Short description (may be empty) |
| `genre` | API `tag[0]` | Human-readable genre string |
| `num_episodes` | API `chapter_count` | Total number of episodes |
| `status` | — | Not in API; inferred from `chapter_count > 0` |
| `tags` | API `tag[]` (comma-separated) | Genre/topic tags; replaced with detailed tags when `--fetch-tags` is used |
| `read_count` | API `read_count` | Number of times read (popularity metric, use for sorting by views) |
| `collect_count` | API `collect_count` | Number of times collected/saved (popularity metric) |

## Deep Tag Scraping (`--fetch-tags`)

The listing API (`/_next/data/.../all-movies/{page}.json`) returns a basic set of genre tags
for each series. However, the tags available on individual movie detail pages are often more
detailed and comprehensive — they may include sub-genres, themes, and mood descriptors not
present in the listing response.

When `--fetch-tags` is enabled, the scraper performs a **second stage** after the initial
scrape completes:

1. Renames the output CSV to `{file}.csv.tmp_enrich` (a safe source backup).
2. Reads rows from the temp source, processes each sequentially.
3. For each row not previously enriched, fetches the detail page (semaphore-limited to 5).
4. Extracts the full tag set from the `tag` array and `tag_list` objects.
5. **Replaces** the CSV's `tags` column with the deduplicated, merged set.
6. Updates the `genre` column to match the first tag from the detail page.
7. Writes the updated row immediately to the final CSV and checkpoints state.

### Resumeable Enrichment

If the enrichment process is interrupted (network failure, Ctrl+C, etc.), it can be resumed
seamlessly:

- The temp source file `{file}.csv.tmp_enrich` persists on disk with all original data.
- The state file tracks which movie IDs have been successfully enriched (`enriched_ids`).
- On restart with `--fetch-tags --resume`, the scraper:
  1. Detects the existing `.tmp_enrich` source file and uses it as input.
  2. Skips movies whose IDs are already in `enriched_ids` (no network request).
  3. Processes only the remaining movies, appending to the final CSV.
- After all rows are processed, the `.tmp_enrich` file is deleted and `enriched_ids` is cleared.

This means you can enrich an existing CSV at any time by running with `--fetch-tags --resume`.
It will pick up from where it left off.

### Shared Incremental Backoff

The enrichment process uses a shared, incremental backoff to handle HTTP 403/429/503 responses:

- Backoff sequence: **10s → 20s → 40s → 60s → 120s → 240s → 300s** (max).
- On any 403, 429, or 503 response, the backoff level increments (up to the maximum) and
  the scraper sleeps for the corresponding duration, then retries.
- On a successful (200) response, the backoff level is immediately **reset to -1** (next
  failure starts at 10s again).
- The backoff is shared (thread-safe via `asyncio.Lock`) across all requests, so one
  rate-limited response slows down all concurrent fetches gracefully.



## Tests

```bash
uv run pytest -xvs tests/
```

Tests use a saved API fixture (`tests/fixtures/page1.json`) — no live network calls.

## Docker

```bash
# build
docker build -t reelspy .

# run with local output directory
docker run --rm -v "%cd%/output:/app" reelspy --max-pages 100

# run everything (all 302 pages, ~3618 series)
docker run --rm -v "%cd%/output:/app" reelspy
```

## Project structure

```
reelspy/               # importable Python package
  __init__.py
  config.py            # ScraperConfig dataclass
  models.py            # pydantic data models
  scraper.py           # core scraping logic
  session_state.py     # JSON state persistence
  csv_writer.py        # append-mode CSV output
  logging_config.py    # structured logging
main.py                # CLI entrypoint
tools/
  discover_genres.py   # helper: build genre code map (dev-time only)
tests/                 # pytest unit tests
  fixtures/page1.json  # sample API response
  test_scraper.py
  test_models.py
  test_session.py
Dockerfile             # python:3.13-slim + uv
pyproject.toml         # package metadata + dependencies
```

## Environment

- **Python** 3.13+
- **curl_cffi** 0.15+ (TLS fingerprint spoofing)
- **pydantic** 2.9+ (data models)
- **uv** (package manager)

All dependencies pinned in `pyproject.toml`.
