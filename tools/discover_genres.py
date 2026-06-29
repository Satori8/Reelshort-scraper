#!/usr/bin/env python3
"""Discover all unique genre codes and names from ReelShort API.

Usage:
    uv run python tools/discover_genres.py
    uv run python tools/discover_genres.py --max-pages 10   # quick test
    uv run python tools/discover_genres.py --output genre_map.json

Output: JSON file mapping book_genre codes to their human-readable names.
"""

import argparse
import asyncio
import json
import sys
from collections import defaultdict
from curl_cffi.requests import AsyncSession


async def fetch_page(session, page_num: int) -> dict | None:
    """Fetch one page from the API and return parsed JSON."""
    url = (
        f"https://www.reelshort.com/_next/data/1782267454600"
        f"/en/movie-genres/all-movies/{page_num}.json"
        f"?slug=all-movies&slug={page_num}"
    )
    try:
        resp = await session.get(url, impersonate="chrome131", timeout=30)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"  [ERROR] Page {page_num}: {e}", file=sys.stderr)
        return None


async def discover_genres(max_pages: int = 0):
    """Scan pages and collect unique (book_genre, tag[0]) mappings.

    Args:
        max_pages: 0 = all pages, otherwise limit

    Returns:
        dict[int, dict]: {code: {"name": str, "tags": [str, ...], "count": int}}
    """
    genres = defaultdict(lambda: {"name": "", "tags": set(), "count": 0})

    async with AsyncSession() as session:
        # First, get total page count from page 1
        data = await fetch_page(session, 1)
        if data is None:
            print("Failed to fetch page 1, aborting.", file=sys.stderr)
            return {}

        total_page = data.get("pageProps", {}).get("totalPage", 302)
        pages_to_scan = min(max_pages, total_page) if max_pages > 0 else total_page

        print(f"Total pages: {total_page}, scanning: {pages_to_scan}")

        # Process page 1 data we already have
        books = data.get("pageProps", {}).get("tagBooks", {}).get("books", [])
        for book in books:
            code = book.get("book_genre")
            tags = book.get("tag", [])
            genres[code]["tags"].update(tags)
            if tags and not genres[code]["name"]:
                genres[code]["name"] = tags[0]
            genres[code]["count"] += 1

        # Fetch remaining pages
        for page in range(2, pages_to_scan + 1):
            data = await fetch_page(session, page)
            if data is None:
                continue

            books = data.get("pageProps", {}).get("tagBooks", {}).get("books", [])
            for book in books:
                code = book.get("book_genre")
                tags = book.get("tag", [])
                genres[code]["tags"].update(tags)
                if tags and not genres[code]["name"]:
                    genres[code]["name"] = tags[0]
                genres[code]["count"] += 1

            if page % 25 == 0:
                print(f"  Progress: {page}/{pages_to_scan}")

        # Convert sets to sorted lists for JSON
        result = {}
        for code, info in sorted(genres.items()):
            result[str(code)] = {
                "name": info["name"],
                "tags": sorted(info["tags"]),
                "count": info["count"],
            }

        return result


def main():
    parser = argparse.ArgumentParser(
        description="Discover unique genre codes from ReelShort API"
    )
    parser.add_argument(
        "--max-pages", type=int, default=0, help="Max pages to scan (0 = all)"
    )
    parser.add_argument(
        "--output",
        default="genre_map.json",
        help="Output JSON file path (default: genre_map.json)",
    )
    args = parser.parse_args()

    result = asyncio.run(discover_genres(max_pages=args.max_pages))

    if result:
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(result, f, indent=2, ensure_ascii=False)
        print(f"\nDiscovered {len(result)} genres -> {args.output}")
        for code, info in result.items():
            print(f"  {code}: {info['name']} ({info['count']} series)")
    else:
        print("No genres discovered.", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
