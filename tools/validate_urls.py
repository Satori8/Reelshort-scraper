#!/usr/bin/env python3
"""Validate that all series URLs in free_series.csv return HTTP 200.

Reads free_series.csv, extracts the url column, and performs
concurrent GET requests with curl_cffi to verify each URL
resolves correctly.
"""

import asyncio
import csv
import sys
import time

from curl_cffi.requests import AsyncSession

CSV_FILE = "free_series.csv"
MAX_CONCURRENCY = 5
REQUEST_DELAY = 0.2
REQUEST_TIMEOUT = 30


async def check_url(
    session: AsyncSession,
    sem: asyncio.Semaphore,
    url: str,
    index: int,
    total: int,
) -> tuple[str, int, str | None]:
    """Check a single URL and return (url, status_code, error_message)."""
    async with sem:
        try:
            resp = await session.get(
                url,
                impersonate="chrome131",
                timeout=REQUEST_TIMEOUT,
            )
            if resp.status_code == 200:
                return url, 200, None
            # Non-200: capture a snippet of the response body for diagnosis
            body_preview = resp.text[:200] if resp.text else "(empty)"
            return url, resp.status_code, body_preview
        except Exception as exc:
            return url, 0, f"Exception: {exc}"


async def main() -> None:
    print(f"Reading URLs from {CSV_FILE} ...", file=sys.stderr)
    try:
        with open(CSV_FILE, encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            urls = [row["url"] for row in reader if row.get("url")]
    except FileNotFoundError:
        print(f"ERROR: {CSV_FILE} not found.", file=sys.stderr)
        sys.exit(1)
    except KeyError:
        print(f"ERROR: {CSV_FILE} has no 'url' column.", file=sys.stderr)
        sys.exit(1)

    total = len(urls)
    if total == 0:
        print("No URLs found. Nothing to validate.", file=sys.stderr)
        return

    print(
        f"Found {total} URLs. Checking with concurrency={MAX_CONCURRENCY}, "
        f"delay={REQUEST_DELAY}s ...",
        file=sys.stderr,
    )
    print(file=sys.stderr)

    sem = asyncio.Semaphore(MAX_CONCURRENCY)
    successes = 0
    failures: list[tuple[str, int, str]] = []

    start_time = time.perf_counter()

    async with AsyncSession() as session:
        tasks = []
        for i, url in enumerate(urls, start=1):
            tasks.append(check_url(session, sem, url, i, total))
            await asyncio.sleep(REQUEST_DELAY)

        # Process results as they complete
        for coro in asyncio.as_completed(tasks):
            url, status, error = await coro
            if status == 200:
                successes += 1
            else:
                failures.append((url, status, error or "(unknown)"))
                print(
                    f"  FAIL  [HTTP {status}] {url}",
                    file=sys.stderr,
                )
                if error:
                    for line in error.splitlines():
                        print(f"    {line}", file=sys.stderr)

    elapsed = time.perf_counter() - start_time

    # Summary
    print(file=sys.stderr)
    print("=" * 60, file=sys.stderr)
    print(
        f"Validation complete in {elapsed:.1f}s",
        file=sys.stderr,
    )
    print(f"  Total URLs checked : {total}", file=sys.stderr)
    print(f"  Success (HTTP 200) : {successes}", file=sys.stderr)
    print(f"  Failed             : {len(failures)}", file=sys.stderr)
    print("=" * 60, file=sys.stderr)

    if failures:
        print(file=sys.stderr)
        print("Failed URLs:", file=sys.stderr)
        for url, status, error in failures:
            print(f"  [{status}] {url}", file=sys.stderr)

    sys.exit(0 if not failures else 1)


if __name__ == "__main__":
    asyncio.run(main())
