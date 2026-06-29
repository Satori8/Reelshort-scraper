"""Core scraper module for the reelspy package.

Orchestrates fetching pages from the ReelShort Next.js API,
parsing JSON, mapping to CSV models, deduplicating, persisting
state, and writing CSV output.
"""

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import datetime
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
        ranking: str = f"reads:{item.read_count}, collects:{item.collect_count}"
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
            ranking=ranking,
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
