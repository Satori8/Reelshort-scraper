# Development Plan — ReelShort Scraper

## Architecture

```
┌─────────────────────────────────────────────────────┐
│                    reelspy package                   │
│                                                      │
│  ┌──────────┐  ┌──────────┐  ┌───────────────────┐  │
│  │  config   │  │  models  │  │  scraper (core)   │  │
│  │ dataclass │  │ pydantic │  │  AsyncSession     │  │
│  │ + .env    │  │ models   │  │  retry/backoff    │  │
│  └────┬─────┘  └────┬─────┘  │  pagination       │  │
│       │              │        │  state persistence│  │
│       │              │        └────────┬──────────┘  │
│  ┌────┴─────┐  ┌────┴─────┐           │             │
│  │logging   │  │ csv_write│  ┌────────┴──────────┐  │
│  │config    │  │ append   │  │  session_state    │  │
│  │debug     │  │ real-time│  │  JSON checkpoint  │  │
│  └──────────┘  └──────────┘  └───────────────────┘  │
│                                                      │
│  ┌────────────────────────────────────────────┐      │
│  │  Entry points                              │      │
│  │  ┌──────────┐  ┌──────────┐  ┌─────────┐  │      │
│  │  │ main.py  │  │ from     │  │ Docker  │  │      │
│  │  │ (CLI)    │  │ reelspy  │  │file     │  │      │
│  │  │          │  │ import * │  │(any)    │  │      │
│  │  └──────────┘  └──────────┘  └─────────┘  │      │
│  └────────────────────────────────────────────┘      │
└─────────────────────────────────────────────────────┘
```

**Package name:** `reelspy` — importable as library OR runnable as CLI.

## Module Details

### config.py

```python
@dataclass
class ScraperConfig:
    base_url: str = "https://www.reelshort.com/_next/data/1782267454600"
    genre_slug: str = "all-movies"
    max_pages: int = 0           # 0 = all
    max_items: int = 0           # 0 = all
    output_file: str = "reelshort_series.csv"
    state_file: str = "scraper_state.json"   # ← session persistence
    request_delay: float = 1.0    # seconds between pages
    timeout: int = 60
    retry_attempts: int = 3
    concurrency: int = 3          # parallel page fetches
    log_level: str = "DEBUG"
    resume: bool = True           # ← auto-resume from state file
    # Proxy extension point — list of proxies for future rotation.
    # Empty list = no proxy. Each fetch_page() accepts proxy as per-request arg.
    # Future: load from file, round-robin rotation.
    proxies: list[str] = field(default_factory=list)
```

### models.py

- `BookItem`: pydantic model mirroring API shape (`_id`, `book_title`, `book_pic`, `special_desc`, `book_genre`, `tag`, `chapter_count`, `read_count`, `collect_count`, etc.)
- `SeriesRecord`: output row model with field mapping + CSV serialization
- `ScraperState`: pydantic model for persistence

```python
class ScraperState(BaseModel):
    last_page: int = 0
    total_collected: int = 0
    collected_ids: set[str] = set()   # dedup across sessions
    start_time: datetime | None = None
    last_activity: datetime | None = None
    config_snapshot: dict = {}
```

### scraper.py — ReelShortScraper

```
┌──────────────────────────────────────────────────────┐
│ ReelShortScraper                                     │
│                                                       │
│   load_state() → resume from last checkpoint          │
│   fetch_page(n, proxy=None) → retry(3) → parse → map  │
│          ↑ proxy arg — per-request, not global       │
│   run() → loop pages → yield records                  │
│            └→ proxies from config: cycle or None     │
│   save_state() → flush JSON checkpoint                │
│   append_csv(records) → real-time file write          │
│   export() → return list[SeriesRecord] for lib use    │
└──────────────────────────────────────────────────────┘
```

**Proxy architecture (not implemented yet):**
- `fetch_page(page_num, proxy=None)` — `proxy` is a per-request `str | None`. No global proxy setting on the session.
- `ScraperConfig.proxies: list[str]` — empty by default. Extension point for future file-based proxy loading.
- Future: a `ProxyRotator` class that loads proxies from a file and cycles them round-robin per request.
- `AsyncSession` is created once (connection pool). If a proxy is passed, curl_cffi applies it per-request via the `proxy` parameter of `.get()`. This works because curl_cffi supports per-request proxy override even with a shared session.
- No proxy file loader, no rotation logic in Phase 1. Only the parameter plumbing.

**State file (`scraper_state.json`)** — updated after every page:
```json
{
  "last_page": 47,
  "total_collected": 564,
  "collected_ids": ["abc123", "def456", ...],
  "start_time": "2026-06-29T10:00:00Z",
  "last_activity": "2026-06-29T10:15:30Z",
  "config_snapshot": {"max_pages": 0, "proxies": [], ...}
}
```

**CSV writing:** write header only if file is new, append each page batch, flush immediately.

### csv_writer.py

- `init_csv(path, columns)` — write header if file absent
- `append_rows(path, rows)` — append + flush
- Uses stdlib `csv.DictWriter`

### session_state.py

- `load_state(path) → ScraperState | None`
- `save_state(path, state)` — atomic write via temp file + rename
- `merge_ids(loaded_ids, new_ids)` — set union

### main.py — CLI entrypoint

```python
# CLI usage
#   python main.py                          # full scrape with auto-resume
#   python main.py --max-pages 5 --no-resume
#   python main.py --max-items 100 --log-level INFO
#   python main.py --proxies http://p1:8080 http://p2:8080  # future: per-request proxy

# Library usage
#   from reelspy import scrape, ScraperConfig
#   async for record in scrape(ScraperConfig(max_pages=5)):
#       print(record)
```

Uses `argparse` with flat args. `--proxies` accepts multiple values (zero or more). Each page fetch uses the next proxy in the list via simple cycling — but proxy rotation logic is not implemented in Phase 1. `--proxies` currently stored in config, passed to `fetch_page()`, always None until rotation is built.

### logging_config.py

```python
# Format: [2026-06-29 10:00:00] [DEBUG] scraper.fetch_page:47 — Page 47 fetched, 12 items, 0.3s
# Levels: DEBUG (default), INFO, WARNING, ERROR
# Log to stderr by default (don't pollute CSV output)
```

### tools/discover_genres.py — Genre code mapper

Separate helper tool, not part of main scraper. Run during development to build genre map.

```python
# Scans all 302 pages, collects unique (book_genre, tag[0]) pairs.
# Outputs genre_map.json for reference:
# {
#   "1": {"name": "Playing Dumb", "tags": ["Playing Dumb", "Sweet Romance", ...]},
#   "15": {"name": "...", "tags": [...]},
#   ...
# }
```

- Iterates all pages (or a representative sample)
- For each unique `book_genre` code, collects the `tag[0]` string as the human name
- Also collects sample `tag` arrays for each genre to understand diversity
- Writes `genre_map.json` + prints summary
- Not imported by the scraper — purely a development aid to understand genre taxonomy

### tests/

- `test_parse_response` — fixture JSON → BookItem
- `test_map_record` — BookItem → SeriesRecord mapping
- `test_dedup` — duplicate _id handling
- `test_resume` — state file save/load cycle
- `test_append_csv` — file append behavior
- `test_pagination_bounds` — max_pages, max_items limits
- Fixture: `tests/fixtures/page1.json` (saved sample from real API)

### Docker — `Dockerfile`

```dockerfile
FROM python:3.13-slim

WORKDIR /app
RUN pip install uv
COPY pyproject.toml .
RUN uv sync
COPY reelspy/ ./reelspy/
COPY main.py .
```

Plus `.dockerignore` (exclude `.tokensave/`, `__pycache__/`, `.git/`).

### README.md

Needs: tech badges (Python, curl_cffi, pydantic, Docker), mermaid architecture diagram, quick-start with uv and docker, CLI reference, library API, session/resume explanation, proxy config, output format.

## Implementation Order

| Step | File | What |
|---|---|---|
| 1 | `reelspy/__init__.py` | Package setup |
| 2 | `reelspy/config.py` | ScraperConfig dataclass |
| 3 | `reelspy/models.py` | BookItem, SeriesRecord, ScraperState |
| 4 | `reelspy/logging_config.py` | Logging setup |
| 5 | `reelspy/session_state.py` | State persistence |
| 6 | `reelspy/csv_writer.py` | Append-mode CSV |
| 7 | `reelspy/scraper.py` | Core scraper (fetch, parse, map, retry, resume) |
| 8 | `main.py` | CLI entrypoint |
| 9 | `tests/` | Fixtures + tests |
| 10 | `tools/discover_genres.py` | Genre code mapper helper |
| 11 | `Dockerfile` + `.dockerignore` | Container |
| 12 | `README.md` | Documentation |
| 13 | `pyproject.toml` | Package metadata + deps |

## Commands

```bash
# dev
uv run python main.py --max-pages 5
uv run pytest -xvs tests/

# docker
docker build -t reelspy .
docker run --rm reelspy --max-pages 50 -o output.csv

# library mode
uv run python -c "
import asyncio
from reelspy import scrape, ScraperConfig
async def main():
    async for r in scrape(ScraperConfig(max_pages=5)):
        print(r.title)
asyncio.run(main())
"
```

## Edge Cases

| Risk | Mitigation |
|---|---|
| IP blocked mid-scrape | State saved every page → `--resume` continues from last page. Proxy plumbing ready for future rotation. |
| Build ID changes | `scraper_state.json` warns if config differs; user can re-init. |
| Power loss / crash | At most 1 page loss (state written after each page). |
| Duplicate across sessions | `collected_ids` set in state dedup across runs. |
| Large CSV (>10k rows) | Append mode means no memory spike — records stream to disk. |
| Genre taxonomy unknown | `tools/discover_genres.py` maps numeric codes to human-readable names before release. |
