# AGENTS.md — ReelSort Scraper

## Project purpose

Scrape all publicly available series from reelshort.com into CSV. The site is a Next.js app with an ISR data route — no HTML scraping needed, the raw JSON has all fields.

## Key API endpoint

```
GET /_next/data/1782267454600/en/movie-genres/all-movies/{page}.json?slug=all-movies&slug={page}
```

- Returns JSON with `pageProps.tagBooks.books[]` — each book is a complete series record.
- `pageProps.total` (3618) / `pageProps.totalPage` (302) — pagination info.
- 12 items per page.
- Works with `impersonate="chrome131"` and basic headers — no cookies required.

## Python environment

- **Python 3.13.7** at `D:\Development\Python3137\python.exe`
- **curl_cffi 0.15.0** with `AsyncSession` — the only HTTP client for this project.
- **pydantic 2.9.0** — data models + validation.
- **pytest** (stdlib `unittest` fallback) — tests.

## CSV field mapping

| CSV field | API key | Notes |
|---|---|---|
| title | `book_title` | |
| url | `_id` | Construct: `https://www.reelshort.com/detail/{_id}` |
| cover_image_url | `book_pic` | Full HTTPS URL |
| description | `special_desc` | String, may be empty |
| genre | `tag[0]` or `book_genre` | Prefer `tag[0]` (human-readable string like "Playing Dumb", "Sweet Romance") over numeric `book_genre`. Use `tools/discover_genres.py` to map codes if needed. |
| num_episodes | `chapter_count` | Integer |
| status | — | Not in API; omit or infer from `chapter_count > 0` |
| tags | `tag` | Array of strings |
| ranking | `read_count`, `collect_count` | Popularity metrics |

## curl_cffi

```python
from curl_cffi.requests import AsyncSession

async with AsyncSession() as s:
    resp = await s.get(url, impersonate="chrome131")
    data = resp.json()
```

- `impersonate="chrome131"` required — the site blocks requests without TLS fingerprint spoofing.
- `AsyncSession` pools connections — create once, reuse.
- No HTML/BeautifulSoup needed for the listing pages. All data comes as JSON from the Next.js data route.

## Project structure

```
reelspy/              # importable package (src-layout)
  __init__.py
  config.py           # ScraperConfig dataclass
  models.py           # BookItem, SeriesRecord, ScraperState
  scraper.py          # ReelShortScraper class
  session_state.py    # JSON state persistence + resume
  csv_writer.py       # append-mode CSV writer
  logging_config.py   # structured debug logging
main.py               # CLI entrypoint (argparse + asyncio.run)
tools/
  discover_genres.py  # helper: scan all pages → genre_map.json (dev-time only)
tests/
  fixtures/page1.json # sample API response
  test_scraper.py
  test_models.py
  test_session.py
Dockerfile            # python:3.13-slim + uv
README.md
pyproject.toml        # package metadata + deps
```

## Architecture

```
Terminal (python main.py)  ←→  reelspy package  ←→  reelshort.com
Docker (docker run)        ←→                  ←→  scraper_state.json
Import (from reelspy import)                   ←→  reelshort_series.csv
```

## Key design decisions

- **Session resume**: every page completes → `scraper_state.json` updated. On restart, `--resume` (default: on) skips already-fetched pages and appends to CSV. Survives IP ban, crash, Ctrl+C.
- **CSV append mode**: header written once per file; each page batch appended + flushed immediately. No data lost on crash.
- **Dual interface**: `reelspy` package exposes `async def scrape(config) → AsyncIterator[SeriesRecord]`. Same code path for CLI `main.py` and library usage.
- **Proxy architecture (not implemented yet)**: `fetch_page(page_num, proxy=None)` accepts proxy per-request, not globally. `ScraperConfig.proxies: list[str]` stores proxy list (empty = none). Future: file-based proxy loading + round-robin rotation per request.
- **Genre discovery**: `tools/discover_genres.py` is a dev-time helper that scans all pages to build a complete numeric-code→name mapping. Not part of the scraper pipeline.
- **No detail page scraping**: all needed fields in the listing endpoint.
- **Private package name**: `reelspy` — not published to PyPI.

## Development commands

```bash
# run
uv run python main.py                     # full scrape (auto-resume)
uv run python main.py --max-pages 5       # quick smoke test
uv run python main.py --max-items 100 --log-level INFO
# proxy support (plumbed but rotation not implemented yet):
uv run python main.py --proxies http://proxy:8080 http://proxy2:8080

# test
uv run pytest -xvs tests/

# docker
docker build -t reelspy .
docker run --rm -v %cd%:/app reelspy --max-pages 50
```

## What to avoid

- **Do not use** `aiohttp`, `httpx`, or `requests` — project constraint is `curl_cffi`.
- **Do not scrape** HTML listing pages — Next.js data route returns complete JSON.
- **Do not scrape** detail pages — all needed fields in listing response.
- **Do not commit** `.tokensave/` — already in `.gitignore`.
- **Do not print** — use `logging` (debug level by default).

## tokensave

- Initialized at project root. Re-index with `tokensave sync --force` after code changes.
