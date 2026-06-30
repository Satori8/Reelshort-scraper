"""Core scraper module for the reelspy package.

Orchestrates fetching pages from the ReelShort Next.js API,
parsing JSON, mapping to CSV models, deduplicating, persisting
state, and writing CSV output.
"""

import asyncio
import csv
import os
import re
import tempfile
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Optional

from curl_cffi.requests import AsyncSession

from reelspy.config import ScraperConfig
from reelspy.models import BookItem, SeriesRecord, ScraperState
from reelspy.session_state import load_state, save_state
from reelspy.csv_writer import init_csv, append_rows
from reelspy.logging_config import setup_logging, get_logger


BACKOFF_SEQUENCE = [10, 20, 40, 60, 120, 240, 300]
"""Shared backoff delays (in seconds) for HTTP 403/429/503 responses."""


class ReelShortScraper:
    """Scrapes series listings from reelshort.com Next.js ISR data route."""

    def __init__(self, config: ScraperConfig) -> None:
        self.config = config
        self.logger = get_logger("scraper")
        self._backoff_level = -1
        self._backoff_lock = asyncio.Lock()

        # Resolve output paths relative to output_dir once (absolute passes through)
        out_dir = Path(config.output_dir)
        out_file = Path(config.output_file)
        self.output_path: Path = (
            out_file if out_file.is_absolute() else out_dir / out_file
        )

        state_f = Path(config.state_file)
        self.state_path: Path = state_f if state_f.is_absolute() else out_dir / state_f

    async def fetch_page(
        self,
        page_num: int,
        session: AsyncSession,
        proxy: Optional[str] = None,
    ) -> tuple[list[BookItem], int]:
        """Fetch a single page from the API.

        Constructs the Next.js data route URL, sends a GET request
        with TLS fingerprint spoofing, and parses the JSON response.

        Args:
            page_num: Page number to fetch (1-indexed).
            session: Shared AsyncSession for connection pooling.
            proxy: Optional proxy URL for this request.

        Returns:
            Tuple of (list of BookItem, total_pages from response).

        Raises:
            Exception: Re-raises the last exception after exhausting retries.
        """
        url = (
            f"{self.config.base_url}/en/movie-genres/"
            f"{self.config.genre_slug}/{page_num}.json"
            f"?slug={self.config.genre_slug}&slug={page_num}"
        )

        last_exception: Optional[Exception] = None

        for attempt in range(self.config.retry_attempts):
            try:
                kwargs: dict = {
                    "impersonate": "chrome131",
                    "timeout": self.config.timeout,
                }
                if proxy:
                    kwargs["proxy"] = proxy

                resp = await session.get(url, **kwargs)
                resp.raise_for_status()

                data = resp.json()

                page_props = data.get("pageProps", {})
                tag_books = page_props.get("tagBooks", {})
                books_data = tag_books.get("books", [])
                total_pages = page_props.get("totalPage", 0)

                items: list[BookItem] = []
                for raw in books_data:
                    try:
                        item = BookItem.model_validate(raw)
                        items.append(item)
                    except Exception as exc:
                        self.logger.warning(
                            "Skipping invalid item on page %d: %s",
                            page_num,
                            exc,
                        )

                return items, total_pages

            except Exception as exc:
                last_exception = exc
                if attempt < self.config.retry_attempts - 1:
                    delay = 2**attempt
                    self.logger.warning(
                        "Page %d, attempt %d/%d failed: %s. Retrying in %.0fs...",
                        page_num,
                        attempt + 1,
                        self.config.retry_attempts,
                        exc,
                        delay,
                    )
                    await asyncio.sleep(delay)
                else:
                    self.logger.error(
                        "Page %d failed after %d attempts: %s",
                        page_num,
                        self.config.retry_attempts,
                        exc,
                    )

        raise last_exception  # type: ignore[misc]

    @staticmethod
    def _get_unique_filename(path: str | Path) -> Path:
        """Return a unique filename by appending an incrementing counter.

        If the file at ``path`` does not exist, returns ``path`` as-is.
        Otherwise appends ``_1``, ``_2``, etc. to the stem until a
        non-existent path is found.

        Args:
            path: Desired output path (string or ``Path``).

        Returns:
            A ``Path`` that does not currently exist on disk.
        """
        p = Path(path)
        if not p.exists():
            return p
        stem = p.stem
        suffix = p.suffix
        parent = p.parent
        counter = 1
        while True:
            new_path = parent / f"{stem}_{counter}{suffix}"
            if not new_path.exists():
                return new_path
            counter += 1

    @staticmethod
    def _clean_string(text: str) -> str:
        """Clean string fields to prevent CSV formatting issues.

        Replaces newlines and carriage returns with spaces,
        and then strips leading/trailing whitespace.

        Args:
            text: Raw string from the API.

        Returns:
            Cleaned string safe for CSV output.
        """
        if not text:
            return ""
        return " ".join(text.splitlines()).strip()

    @staticmethod
    def _slugify(title: str) -> str:
        """Convert a title to a URL-friendly slug.

        Replaces non-alphanumeric sequences with hyphens,
        strips leading/trailing hyphens, and lowercases.

        Args:
            title: The series title.

        Returns:
            URL-safe slug string.
        """
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", title)
        return slug.strip("-").lower()

    def _map_to_record(self, item: BookItem) -> SeriesRecord:
        """Map API BookItem to output SeriesRecord.

        Args:
            item: Raw API book item from the listing endpoint.

        Returns:
            Mapped series record ready for CSV output.
        """
        genre: str
        if item.tag and item.tag[0]:
            genre = item.tag[0]
        else:
            genre = str(item.book_genre)

        # Clean all string fields to prevent CSV formatting and line-breaking issues
        title = self._clean_string(item.book_title)
        description = self._clean_string(item.special_desc or "")
        genre = self._clean_string(genre)

        cleaned_tags = [self._clean_string(t) for t in item.tag] if item.tag else []
        cleaned_tags = [t for t in cleaned_tags if t]
        tags = ",".join(cleaned_tags)

        slug = self._slugify(title)
        url: str = f"https://www.reelshort.com/movie/{slug}-{item.id}"

        return SeriesRecord(
            title=title,
            url=url,
            cover_image_url=item.book_pic,
            description=description,
            genre=genre,
            num_episodes=item.chapter_count,
            tags=tags,
            read_count=item.read_count,
            collect_count=item.collect_count,
        )

    async def run(self) -> AsyncIterator[SeriesRecord]:
        """Main scraper loop.

        Orchestrates the full scrape: sets up CSV, resumes state,
        fetches pages sequentially, maps records, deduplicates,
        writes to CSV, and persists state after each page.

        Yields:
            Each scraped SeriesRecord as it is collected.
        """
        setup_logging(self.config.log_level)

        # Auto-increment output filenames on fresh runs if files already exist
        if not self.config.resume:
            new_output = self._get_unique_filename(self.output_path)
            if new_output != self.output_path:
                self.state_path = self._get_unique_filename(self.state_path)
                self.output_path = new_output
                self.logger.info(
                    "Output file exists on fresh run — auto-incrementing: "
                    "output=%s, state=%s",
                    self.output_path,
                    self.state_path,
                )

        columns = list(SeriesRecord.model_fields.keys())
        is_new = init_csv(str(self.output_path), columns)
        self.logger.info(
            "CSV %s: %s",
            "created" if is_new else "appended",
            self.output_path,
        )

        # Resume / state initialisation
        state: Optional[ScraperState] = None
        start_page: int = 1
        start_pass: int = 1
        collected_ids: set[str] = set()
        records_collected: int = 0

        if self.config.resume:
            loaded = load_state(str(self.state_path))
            if loaded is not None:
                state = loaded
                collected_ids = set(state.collected_ids)
                records_collected = state.total_collected
                start_pass = state.current_pass
                start_page = state.last_page + 1 if state.last_page > 0 else 1

                # If the previous pass was completed (reached max_pages),
                # advance to the next pass automatically.
                if (
                    self.config.max_pages > 0
                    and state.last_page >= self.config.max_pages
                ) or (
                    state.completed
                ):
                    start_pass = state.current_pass + 1
                    start_page = 1
                    self.logger.info(
                        "Pass %d completed, advancing to pass %d",
                        state.current_pass,
                        start_pass,
                    )

                if state.config_snapshot:
                    current_snapshot = self._config_snapshot()
                    if state.config_snapshot != current_snapshot:
                        self.logger.warning(
                            "Configuration has changed since the last "
                            "run. Resuming may produce inconsistent "
                            "results."
                        )

                self.logger.info(
                    "Resuming from pass %d, page %d "
                    "(collected %d items so far)",
                    start_pass,
                    start_page,
                    state.total_collected,
                )

        if state is None:
            state = ScraperState(
                start_time=datetime.now(),
                config_snapshot=self._config_snapshot(),
            )
            self.logger.info("Starting fresh scrape from page 1")

        # Main fetch loop — outer pass loop
        all_done = False
        for pass_num in range(start_pass, self.config.passes + 1):
            if all_done:
                break

            if pass_num > start_pass:
                # Starting a new pass — reset pagination
                start_page = 1
                total_pages = 0

            page = start_page
            total_pages = 0  # Will be set on first fetch of each pass

            self.logger.info(
                "Starting pass %d/%d from page %d",
                pass_num,
                self.config.passes,
                page,
            )

            async with AsyncSession() as session:
                try:
                    while True:
                        if total_pages > 0 and page > total_pages:
                            self.logger.info(
                                "Pass %d: reached last page %d, stopping",
                                pass_num,
                                total_pages,
                            )
                            break

                        if (
                            self.config.max_pages > 0
                            and page > self.config.max_pages
                        ):
                            self.logger.info(
                                "Pass %d: reached max_pages limit of %d, stopping",
                                pass_num,
                                self.config.max_pages,
                            )
                            break

                        # Simple proxy cycling — round-robin through configured proxies
                        proxy: Optional[str] = None
                        if self.config.proxies:
                            proxy = self.config.proxies[
                                (page - 1) % len(self.config.proxies)
                            ]

                        items, total_pages = await self.fetch_page(
                            page, session, proxy=proxy
                        )

                        if not items:
                            self.logger.info(
                                "Pass %d: page %d returned no items, stopping",
                                pass_num,
                                page,
                            )
                            break

                        new_records: list[SeriesRecord] = []
                        for item in items:
                            if item.id in collected_ids:
                                continue
                            if self.config.only_free and item.is_paid != 0:
                                self.logger.debug(
                                    "Skipping paid series '%s' (is_paid=%d)",
                                    item.book_title,
                                    item.is_paid,
                                )
                                continue
                            record = self._map_to_record(item)
                            new_records.append(record)
                            collected_ids.add(item.id)

                        if new_records:
                            written = append_rows(
                                str(self.output_path), new_records
                            )
                            records_collected += written

                            self.logger.info(
                                "Pass %d/%d - Page %d/%d: collected %d new "
                                "items (total: %d)",
                                pass_num,
                                self.config.passes,
                                page,
                                total_pages,
                                written,
                                records_collected,
                            )

                            for record in new_records:
                                yield record

                        state.current_pass = pass_num
                        state.last_page = page
                        state.total_collected = records_collected
                        state.collected_ids = sorted(collected_ids)
                        state.last_activity = datetime.now()
                        save_state(str(self.state_path), state)

                        if (
                            self.config.max_items > 0
                            and records_collected >= self.config.max_items
                        ):
                            self.logger.info(
                                "Pass %d: reached max_items limit of %d, "
                                "stopping all passes",
                                pass_num,
                                self.config.max_items,
                            )
                            all_done = True
                            break

                        page += 1

                        if self.config.request_delay > 0:
                            await asyncio.sleep(self.config.request_delay)

                except (KeyboardInterrupt, asyncio.CancelledError):
                    self.logger.warning(
                        "Pass %d: interrupted after page %d. Saving state...",
                        pass_num,
                        page,
                    )
                    state.current_pass = pass_num
                    state.last_page = page - 1
                    state.total_collected = records_collected
                    state.collected_ids = sorted(collected_ids)
                    state.last_activity = datetime.now()
                    save_state(str(self.state_path), state)
                    self.logger.info("State saved. Exiting.")
                    raise

        # All passes completed — final logging
        self.logger.info(
            "All %d pass(es) complete. Collected %d unique records.",
            self.config.passes,
            records_collected,
        )

        # --- Second-stage: deep tag enrichment (only after all passes) ---
        if self.config.fetch_tags:
            self.logger.info("Starting deep tag enrichment from detail pages...")
            await self.enrich_tags_from_detail_pages()

        # Mark session as completed so the wizard doesn't prompt to resume again
        state.completed = True
        save_state(str(self.state_path), state)

    def _config_snapshot(self) -> dict:
        """Build a snapshot dict of ALL config fields for resume comparison
        and config restoration.

        Returns:
            Dictionary of all ``ScraperConfig`` field values.
        """
        import dataclasses

        return {
            f.name: getattr(self.config, f.name)
            for f in dataclasses.fields(self.config)
        }

    async def enrich_tags_from_detail_pages(self) -> None:
        """Second-stage deep tag scraping from individual movie detail pages.

        Uses a resumeable algorithm: renames the output CSV to a temporary
        source file (``.tmp_enrich``), processes each row sequentially with
        shared incremental backoff for HTTP 403/429/503, writes updated rows
        immediately to the final output CSV, and checkpoints state after each
        movie. On interruption, the ``.tmp_enrich`` source file persists so
        that a future run can resume exactly where it left off.
        """
        csv_path = self.output_path
        tmp_src = csv_path.with_suffix(csv_path.suffix + ".tmp_enrich")

        # Check if either the target CSV or a temp source exists
        if not csv_path.exists() and not tmp_src.exists():
            self.logger.warning(
                "CSV file %s not found; skipping deep tag enrichment.", csv_path
            )
            return

        # Resume check: if a temp source already exists, a previous
        # enrichment run was interrupted — use it as the source.
        if tmp_src.exists():
            src_path = tmp_src
            self.logger.info(
                "Found interrupted enrichment source %s; resuming...", tmp_src
            )
        else:
            src_path = csv_path

        # Load or initialise state
        loaded = load_state(str(self.state_path))
        state: ScraperState
        if loaded is not None:
            state = loaded
            self.logger.info(
                "Loaded state: %d enriched IDs so far",
                len(state.enriched_ids),
            )
        else:
            state = ScraperState(
                start_time=datetime.now(),
                config_snapshot=self._config_snapshot(),
            )

        enriched_set: set[str] = set(state.enriched_ids)

        # Rename the output CSV to the temp source (only on first run)
        if src_path == csv_path:
            self.logger.info(
                "Renaming %s -> %s for safe enrichment...", csv_path, tmp_src
            )
            os.replace(str(csv_path), str(tmp_src))
            src_path = tmp_src

        # Open source for reading, destination for writing
        with src_path.open(encoding="utf-8", newline="") as src_f:
            reader = csv.DictReader(src_f, delimiter=";")
            fieldnames = reader.fieldnames
            if not fieldnames:
                self.logger.error("Source CSV has no headers; cannot enrich.")
                return

            with open(str(csv_path), "w", encoding="utf-8", newline="") as dst_f:
                writer = csv.DictWriter(dst_f, fieldnames=fieldnames, delimiter=";")
                writer.writeheader()

                total = 0
                updated = 0
                skipped = len(enriched_set)
                errors = 0
                sem = asyncio.Semaphore(5)

                for row in reader:
                    total += 1
                    title = row.get("title", "")
                    url = row.get("url", "")
                    movie_id = url.rsplit("-", 1)[-1] if url else ""

                    if movie_id and movie_id in enriched_set:
                        # Already enriched in a previous run — pass through
                        writer.writerow(row)
                        dst_f.flush()
                        if total % 10 == 0:
                            self.logger.info(
                                "Enrich resume: row %d already enriched, skipping",
                                total,
                            )
                        continue

                    if not movie_id or not title:
                        writer.writerow(row)
                        dst_f.flush()
                        continue

                    # --- Fetch detail page with backoff ---
                    slug = self._slugify(title)
                    detail_url = (
                        f"{self.config.base_url}/en/movie/{slug}-{movie_id}.json"
                        f"?slug={slug}-{movie_id}"
                    )

                    detail_data: dict = {}
                    fetch_ok = False
                    for attempt in range(self.config.retry_attempts):
                        try:
                            async with sem:
                                async with AsyncSession() as detail_session:
                                    resp = await detail_session.get(
                                        detail_url,
                                        impersonate="chrome131",
                                        timeout=self.config.timeout,
                                    )
                                    status = getattr(resp, "status_code", 0)

                                    # Shared incremental backoff for 403/429/503
                                    if status in (403, 429, 503):
                                        async with self._backoff_lock:
                                            idx = min(
                                                self._backoff_level + 1,
                                                len(BACKOFF_SEQUENCE) - 1,
                                            )
                                            self._backoff_level = idx
                                            delay = BACKOFF_SEQUENCE[idx]
                                        self.logger.warning(
                                            "Received %d, backing off for %ds",
                                            status,
                                            delay,
                                        )
                                        await asyncio.sleep(delay)
                                        continue  # retry

                                    resp.raise_for_status()
                                    detail_data = resp.json()
                                    # Success — reset backoff level
                                    async with self._backoff_lock:
                                        self._backoff_level = -1
                                    fetch_ok = True
                                    break
                        except Exception as exc:
                            if attempt < self.config.retry_attempts - 1:
                                delay = 2**attempt
                                self.logger.warning(
                                    "Detail fetch attempt %d/%d failed for "
                                    "'%s': %s. Retrying in %.0fs...",
                                    attempt + 1,
                                    self.config.retry_attempts,
                                    title,
                                    exc,
                                    delay,
                                )
                                await asyncio.sleep(delay)
                                continue
                            self.logger.warning(
                                "Failed to fetch detail page for '%s' (%s): %s",
                                title,
                                movie_id,
                                exc,
                            )
                            break

                    if fetch_ok:
                        # Parse the detail page response
                        page_props = detail_data.get("pageProps", {})
                        detail = page_props.get("data", {})

                        # Collect tags from both sources
                        all_tags: list[str] = []
                        tag_raw = detail.get("tag", [])
                        if isinstance(tag_raw, list):
                            all_tags.extend(tag_raw)

                        tag_list_raw = detail.get("tag_list", [])
                        if isinstance(tag_list_raw, list):
                            for t in tag_list_raw:
                                if isinstance(t, dict) and "text" in t:
                                    all_tags.append(t["text"])

                        # Deduplicate while preserving order (first occurrence wins)
                        seen: set[str] = set()
                        deduped: list[str] = []
                        for t in all_tags:
                            if t not in seen:
                                seen.add(t)
                                deduped.append(t)

                        if deduped:
                            cleaned_deduped = [self._clean_string(t) for t in deduped]
                            cleaned_deduped = [t for t in cleaned_deduped if t]
                            row["tags"] = ",".join(cleaned_deduped)
                            if tag_raw and tag_raw[0]:
                                row["genre"] = self._clean_string(tag_raw[0])
                            else:
                                row["genre"] = (
                                    cleaned_deduped[0] if cleaned_deduped else ""
                                )
                        updated += 1
                    else:
                        errors += 1

                    writer.writerow(row)
                    dst_f.flush()

                    # Checkpoint: save enriched ID
                    if movie_id and fetch_ok:
                        enriched_set.add(movie_id)
                        state.enriched_ids = sorted(enriched_set)
                        state.last_activity = datetime.now()
                        save_state(str(self.state_path), state)

                    # Gentle request delay
                    if self.config.request_delay > 0:
                        await asyncio.sleep(self.config.request_delay)

                    if total % 10 == 0:
                        self.logger.info(
                            "Deep tag progress: %d rows (updated: %d, "
                            "errors: %d, skipped: %d)",
                            total,
                            updated,
                            errors,
                            skipped,
                        )

        # All rows processed successfully — clean up
        try:
            tmp_src.unlink()
            self.logger.info("Removed temporary source %s", tmp_src)
        except OSError as exc:
            self.logger.warning("Could not remove temp source %s: %s", tmp_src, exc)

        state.enriched_ids = []
        save_state(str(self.state_path), state)

        self.logger.info(
            "Deep tag enrichment complete: %d rows processed, "
            "%d updated, %d errors, %d resumed-skipped",
            total,
            updated,
            errors,
            skipped,
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def scrape(
    config: Optional[ScraperConfig] = None,
) -> AsyncIterator[SeriesRecord]:
    """Scrape all series from reelshort.com.

    Can be used both as CLI backend and library function.

    Args:
        config: ScraperConfig instance. Defaults to ScraperConfig().

    Yields:
        SeriesRecord for each scraped series.

    Example:
        async for record in scrape(ScraperConfig(max_pages=5)):
            print(record.title)
    """
    if config is None:
        config = ScraperConfig()

    scraper = ReelShortScraper(config)
    async for record in scraper.run():
        yield record
