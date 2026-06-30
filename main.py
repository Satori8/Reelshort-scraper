"""CLI entrypoint for the reelspy scraper.

Parses command-line arguments, creates a ScraperConfig, and runs the
scrape() async generator, printing progress to stderr.
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from reelspy import scrape, ScraperConfig
from reelspy.session_state import load_state


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""
    parser = argparse.ArgumentParser(
        description="Scrape series listings from reelshort.com into CSV",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  python main.py                          # full scrape (auto-resume)\n"
            "  python main.py --max-pages 5            # quick smoke test\n"
            "  python main.py --max-items 100 --log-level INFO\n"
            "  python main.py --no-resume --delay 0.5  # fresh scrape, faster\n"
        ),
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=0,
        help="Maximum pages to scrape per pass (0 = all, default: 0)",
    )
    parser.add_argument(
        "--passes",
        type=int,
        default=5,
        help="Number of full scraping passes (default: 5)",
    )
    parser.add_argument(
        "--max-items",
        type=int,
        default=0,
        help="Maximum items to collect (0 = all, default: 0)",
    )
    parser.add_argument(
        "--output-dir",
        default="output",
        help="Output directory for CSV and state files (default: output)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default="reelshort_series.csv",
        help="Output CSV file path (default: reelshort_series.csv)",
    )
    parser.add_argument(
        "--proxies",
        nargs="*",
        default=[],
        help="Proxy URLs for requests (variadic, e.g. --proxies http://p1 http://p2)",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=1.0,
        help="Delay between page requests in seconds (default: 1.0)",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=3,
        help="Concurrent page fetches (reserved for future use, default: 3)",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=60,
        help="Request timeout in seconds (default: 60)",
    )
    parser.add_argument(
        "--retry",
        type=int,
        default=3,
        help="Retry attempts per page (default: 3)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Logging level (default: INFO)",
    )
    parser.add_argument(
        "--no-resume",
        action="store_true",
        help="Disable auto-resume from previous state file",
    )
    parser.add_argument(
        "--state-file",
        default="scraper_state.json",
        help="Path to scraper state file (default: scraper_state.json)",
    )
    parser.add_argument(
        "--all-series",
        action="store_true",
        help="Scrape all series including paid ones (default: only completely free series)",
    )
    parser.add_argument(
        "--fetch-tags",
        action="store_true",
        help="Fetch deep tags from individual movie detail pages",
    )
    return parser


def _run_wizard() -> ScraperConfig:
    """Interactive configuration wizard for the scraper.

    Prompts the user for scraper settings via stdin. Only invoked when
    the script is run interactively with no command-line arguments.
    """
    print("=== ReelShort Scraper  Interactive Setup ===", file=sys.stderr)
    print(file=sys.stderr)

    # --- Auto-detect unfinished session ---
    state_file = Path("output") / "scraper_state.json"
    if state_file.exists():
        loaded = load_state(str(state_file))
        if loaded is not None and loaded.last_page > 0 and not loaded.completed:
            raw = input(
                f"An unfinished session was detected (Page {loaded.last_page}, "
                f"{loaded.total_collected} series collected). "
                f"Do you want to resume? (Y/n): "
            ).strip()
            resume = raw.lower() not in ("n", "no", "")
            if resume:
                print(file=sys.stderr)
                print("Resuming previous session.", file=sys.stderr)
                print(file=sys.stderr)
                # Restore full config from the saved state snapshot
                snapshot = loaded.config_snapshot or {}
                import dataclasses
                valid_keys = {f.name for f in dataclasses.fields(ScraperConfig)}
                config_args = {k: v for k, v in snapshot.items() if k in valid_keys}
                config_args["resume"] = True
                config_args["output_dir"] = "output"
                config_args["state_file"] = str(state_file)
                return ScraperConfig(**config_args)

    def _prompt(text: str, default: str = "") -> str:
        full = f"{text} [{default}]: " if default else f"{text}: "
        try:
            raw = input(full).strip()
        except (EOFError, KeyboardInterrupt):
            print(file=sys.stderr)
            raise
        return raw if raw else default

    raw = _prompt("Max pages to scrape (0 = all)", "0")
    try:
        max_pages = int(raw)
    except ValueError:
        print(f"  Invalid number '{raw}', using 0.", file=sys.stderr)
        max_pages = 0

    raw = _prompt("Max items to collect (0 = all)", "0")
    try:
        max_items = int(raw)
    except ValueError:
        print(f"  Invalid number '{raw}', using 0.", file=sys.stderr)
        max_items = 0

    output_file = _prompt("Output CSV file", "reelshort_series.csv")

    raw = _prompt("Delay between requests (seconds)", "1.0")
    try:
        request_delay = float(raw)
    except ValueError:
        print(f"  Invalid number '{raw}', using 1.0.", file=sys.stderr)
        request_delay = 1.0

    raw = _prompt("Proxies (comma-separated, leave empty for none)")
    proxies = [p.strip() for p in raw.split(",") if p.strip()] if raw else []

    raw = _prompt("Resume from last checkpoint? (Y/n)", "Y")
    resume = raw.lower() not in ("n", "no")

    raw = _prompt("Scrape ONLY completely free series (is_paid == 0)? (Y/n)", "Y")
    only_free = raw.lower() not in ("n", "no")

    raw = _prompt("Fetch deep tags from detail pages? (y/N)", "N")
    fetch_tags = raw.lower() in ("y", "yes")

    raw = _prompt("Number of scraping passes", "5")
    try:
        passes = int(raw)
    except ValueError:
        print(f"  Invalid number '{raw}', using 5.", file=sys.stderr)
        passes = 5

    print(file=sys.stderr)
    print("Setup complete. Starting scrape...", file=sys.stderr)
    print(file=sys.stderr)

    return ScraperConfig(
        max_pages=max_pages,
        max_items=max_items,
        passes=passes,
        output_dir="output",
        output_file=output_file,
        proxies=proxies,
        request_delay=request_delay,
        resume=resume,
        only_free=only_free,
        fetch_tags=fetch_tags,
    )


async def main_async() -> None:
    """Async entrypoint: parse args / run wizard, build config, run scrape loop."""
    # Interactive wizard when run without arguments in a terminal
    if len(sys.argv) == 1 and sys.stdin.isatty():
        config = _run_wizard()
    else:
        parser = build_parser()
        args = parser.parse_args()

        config = ScraperConfig(
            max_pages=args.max_pages,
            max_items=args.max_items,
            passes=args.passes,
            output_dir=args.output_dir,
            output_file=args.output,
            proxies=list(args.proxies),
            request_delay=args.delay,
            concurrency=args.concurrency,
            timeout=args.timeout,
            retry_attempts=args.retry,
            log_level=args.log_level,
            resume=not args.no_resume,
            state_file=args.state_file,
            only_free=not args.all_series,
            fetch_tags=args.fetch_tags,
        )

    # --- Startup banner (stderr) ---
    print("ReelShort Scraper", file=sys.stderr)
    print(f"  Output dir : {config.output_dir}", file=sys.stderr)
    print(f"  Output     : {config.output_file}", file=sys.stderr)
    print(f"  Passes     : {config.passes}", file=sys.stderr)
    print(f"  Max pages  : {config.max_pages or 'all'}", file=sys.stderr)
    print(f"  Max items  : {config.max_items or 'all'}", file=sys.stderr)
    print(f"  Resume     : {config.resume}", file=sys.stderr)
    print(f"  Log level  : {config.log_level}", file=sys.stderr)
    print(f"  Only free  : {config.only_free}", file=sys.stderr)
    print(f"  Fetch tags : {config.fetch_tags}", file=sys.stderr)
    if config.proxies:
        print(f"  Proxies    : {len(config.proxies)} configured", file=sys.stderr)
    print(file=sys.stderr)

    # --- Scrape loop ---
    start_time = time.perf_counter()
    total = 0
    next_progress = 100  # print every 100 records

    try:
        async for _record in scrape(config):
            total += 1
            if total >= next_progress:
                elapsed = time.perf_counter() - start_time
                rate = total / elapsed if elapsed > 0 else 0
                print(
                    f"Scraped {total} series... ({rate:.1f} items/s)",
                    file=sys.stderr,
                )
                next_progress += 100
    except asyncio.CancelledError:
        elapsed = time.perf_counter() - start_time
        print(
            f"\nInterrupted after {total} items ({elapsed:.1f}s elapsed). State saved.",
            file=sys.stderr,
        )
        raise

    # --- Completion summary ---
    elapsed = time.perf_counter() - start_time
    rate = total / elapsed if elapsed > 0 else 0
    print(file=sys.stderr)
    print(
        f"Scrape complete: {total} items in {elapsed:.1f}s ({rate:.1f} items/s)",
        file=sys.stderr,
    )
    print(f"Output written to: {config.output_file}", file=sys.stderr)


def main() -> None:
    """Synchronous entrypoint."""
    try:
        asyncio.run(main_async())
    except KeyboardInterrupt:
        print("\nScraper stopped by user.", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
