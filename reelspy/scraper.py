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


class ReelShortScraper:
    """Scrapes series listings from reelshort.com Next.js ISR data route."""

    def __init__(self, config: ScraperConfig) -> None:
        self.config = config
        self.logger = get_logger("scraper")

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

        tags: str = ";".join(item.tag) if item.tag else ""
        slug = self._slugify(item.book_title)
        url: str = f"https://www.reelshort.com/movie/{slug}-{item.id}"

        return SeriesRecord(
            title=item.book_title,
            url=url,
            cover_image_url=item.book_pic,
            description=item.special_desc or "",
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
            original_output = Path(self.config.output_file)
            original_state = Path(self.config.state_file)
            new_output = self._get_unique_filename(original_output)
            if new_output != original_output:
                new_state = self._get_unique_filename(original_state)
                self.config.output_file = str(new_output)
                self.config.state_file = str(new_state)
                self.logger.info(
                    "Output file exists on fresh run — auto-incrementing: "
                    "output=%s, state=%s",
                    self.config.output_file,
                    self.config.state_file,
                )

        columns = list(SeriesRecord.model_fields.keys())
        is_new = init_csv(self.config.output_file, columns)
        self.logger.info(
            "CSV %s: %s",
            "created" if is_new else "appended",
            self.config.output_file,
        )

        # Resume / state initialisation
        state: Optional[ScraperState] = None
        start_page: int = 1
        collected_ids: set[str] = set()
        records_collected: int = 0

        if self.config.resume:
            loaded = load_state(self.config.state_file)
            if loaded is not None:
                state = loaded
                collected_ids = set(state.collected_ids)
                records_collected = state.total_collected
                start_page = state.last_page + 1 if state.last_page > 0 else 1

                if state.config_snapshot:
                    current_snapshot = self._config_snapshot()
                    if state.config_snapshot != current_snapshot:
                        self.logger.warning(
                            "Configuration has changed since the last "
                            "run. Resuming may produce inconsistent "
                            "results."
                        )

                self.logger.info(
                    "Resuming from page %d (collected %d items so far)",
                    start_page,
                    state.total_collected,
                )

        if state is None:
            state = ScraperState(
                start_time=datetime.now(),
                config_snapshot=self._config_snapshot(),
            )
            self.logger.info("Starting fresh scrape from page 1")

        # Main fetch loop
        page = start_page
        total_pages = 0

        async with AsyncSession() as session:
            try:
                while True:
                    if total_pages > 0 and page > total_pages:
                        self.logger.info("Reached last page %d, stopping", total_pages)
                        break

                    if self.config.max_pages > 0 and page > self.config.max_pages:
                        self.logger.info(
                            "Reached max_pages limit of %d, stopping",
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
                        self.logger.info("Page %d returned no items, stopping", page)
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
                        written = append_rows(self.config.output_file, new_records)
                        records_collected += written

                        self.logger.info(
                            "Page %d/%d: collected %d new items (total: %d)",
                            page,
                            total_pages,
                            written,
                            records_collected,
                        )

                        for record in new_records:
                            yield record

                    state.last_page = page
                    state.total_collected = records_collected
                    state.collected_ids = sorted(collected_ids)
                    state.last_activity = datetime.now()
                    save_state(self.config.state_file, state)

                    if (
                        self.config.max_items > 0
                        and records_collected >= self.config.max_items
                    ):
                        self.logger.info(
                            "Reached max_items limit of %d, stopping",
                            self.config.max_items,
                        )
                        break

                    page += 1

                    if self.config.request_delay > 0:
                        await asyncio.sleep(self.config.request_delay)

            except (KeyboardInterrupt, asyncio.CancelledError):
                self.logger.warning("Interrupted after page %d. Saving state...", page)
                state.last_page = page - 1
                state.total_collected = records_collected
                state.collected_ids = sorted(collected_ids)
                state.last_activity = datetime.now()
                save_state(self.config.state_file, state)
                self.logger.info("State saved. Exiting.")
                raise

        self.logger.info(
            "Scrape complete. Collected %d records across %d pages.",
            records_collected,
            page - start_page + 1,
        )

        # --- Second-stage: deep tag enrichment ---
        if self.config.fetch_tags:
            self.logger.info("Starting deep tag enrichment from detail pages...")
            await self.enrich_tags_from_detail_pages()

    def _config_snapshot(self) -> dict:
        """Build a snapshot dict of config fields for resume comparison.

        Returns:
            Dictionary of config values to compare on resume.
        """
        return {
            "base_url": self.config.base_url,
            "genre_slug": self.config.genre_slug,
            "max_items": self.config.max_items,
            "output_file": self.config.output_file,
        }

    async def enrich_tags_from_detail_pages(self) -> None:
        """Second-stage deep tag scraping from individual movie detail pages.

        Reads the output CSV, fetches each movie's detail page API endpoint,
        extracts the full tag set (from ``tag`` and ``tag_list``), deduplicates,
        and replaces the tags/genre in the CSV atomically.
        """
        csv_path = Path(self.config.output_file)
        if not csv_path.exists():
            self.logger.warning(
                "CSV file %s not found; skipping deep tag enrichment.", csv_path
            )
            return

        # Read all rows
        with csv_path.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames
            rows = list(reader)

        if not fieldnames:
            self.logger.error("CSV has no headers; cannot enrich.")
            return

        if not rows:
            self.logger.info("No rows to enrich.")
            return

        total = len(rows)
        updated = 0
        errors = 0
        sem = asyncio.Semaphore(5)

        self.logger.info("Enriching tags for %d movies (concurrency=5)...", total)

        async def enrich_one(row: dict) -> dict:
            """Fetch detail page for one row and update tags/genre."""
            title = row.get("title", "")
            url = row.get("url", "")
            # Extract movie_id: last part after the final hyphen
            movie_id = url.rsplit("-", 1)[-1] if url else ""
            if not movie_id or not title:
                return row

            slug = self._slugify(title)
            detail_url = (
                f"{self.config.base_url}/en/movie/{slug}-{movie_id}.json"
                f"?slug={slug}-{movie_id}"
            )

            data: dict = {}
            for attempt in range(self.config.retry_attempts):
                try:
                    async with sem:
                        async with AsyncSession() as detail_session:
                            resp = await detail_session.get(
                                detail_url,
                                impersonate="chrome131",
                                timeout=self.config.timeout,
                            )
                            resp.raise_for_status()
                            data = resp.json()
                except Exception as exc:
                    if attempt < self.config.retry_attempts - 1:
                        await asyncio.sleep(2**attempt)
                        continue
                    self.logger.warning(
                        "Failed to fetch detail page for '%s' (%s): %s",
                        title,
                        movie_id,
                        exc,
                    )
                    return row

            # Parse the detail page response
            page_props = data.get("pageProps", {})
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
                row["tags"] = ";".join(deduped)
                # Update genre from the first tag if available
                if tag_raw and tag_raw[0]:
                    row["genre"] = tag_raw[0]
                else:
                    row["genre"] = deduped[0]

            return row

        # Process rows with progress logging
        tasks = [enrich_one(row) for row in rows]
        for i, coro in enumerate(asyncio.as_completed(tasks), start=1):
            result = await coro
            if result.get("tags") != rows[i - 1].get("tags"):
                updated += 1
            else:
                errors += 1  # fetch or parse failed
            if i % 10 == 0 or i == total:
                self.logger.info(
                    "Deep tag progress: %d/%d (updated: %d, errors: %d)",
                    i,
                    total,
                    updated,
                    errors,
                )

        # Write updated rows to temp file, then atomically replace
        fd, tmp_path = tempfile.mkstemp(
            suffix=".csv",
            prefix="reelshort_tags_",
            dir=str(csv_path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                for row in rows:
                    writer.writerow(row)
                f.flush()
            os.replace(tmp_path, str(csv_path))
        except BaseException:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

        self.logger.info(
            "Deep tag enrichment complete: %d rows updated, %d errors",
            updated,
            errors,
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
