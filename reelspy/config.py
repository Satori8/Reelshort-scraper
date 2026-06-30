from dataclasses import dataclass, field


@dataclass
class ScraperConfig:
    base_url: str = "https://www.reelshort.com/_next/data/1782267454600"
    genre_slug: str = "all-movies"
    max_pages: int = 0  # 0 = all
    max_items: int = 0  # 0 = all
    output_dir: str = "output"
    output_file: str = "reelshort_series.csv"
    state_file: str = "scraper_state.json"  # session persistence
    request_delay: float = 1.0  # seconds between pages
    timeout: int = 60
    retry_attempts: int = 3
    concurrency: int = 3  # parallel page fetches
    log_level: str = "INFO"
    resume: bool = True  # auto-resume from state file
    # Proxy extension point — list of proxies for future rotation.
    # Empty list = no proxy. fetch_page() accepts proxy as per-request arg.
    # Future: load from file, round-robin rotation.
    proxies: list[str] = field(default_factory=list)
    only_free: bool = True  # filter: only completely free series (is_paid == 0)
    passes: int = 5  # number of full scraping passes (ISR caching may drift)
    fetch_tags: bool = False  # second-stage: fetch deep tags from detail pages
