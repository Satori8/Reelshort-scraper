from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field


class BookItem(BaseModel):
    """Raw API response item from reelshort.com /_next/data/*.json"""

    id: str = Field(alias="_id")
    book_title: str
    book_pic: str  # Full HTTPS URL to cover image
    special_desc: str = ""  # May be empty
    book_genre: int  # Numeric genre code (use tag[0] for human-readable)
    tag: list[str]  # Array of tag strings, tag[0] is human-readable genre name
    chapter_count: int
    read_count: int = 0
    collect_count: int = 0
    is_paid: int = 0

    model_config = {
        "extra": "ignore",
        "populate_by_name": True,
    }


class SeriesRecord(BaseModel):
    """Output record mapped to CSV columns"""

    title: str
    url: str  # Constructed from _id
    cover_image_url: str
    description: str = ""
    genre: str = ""  # Prefer tag[0], fallback to str(book_genre)
    num_episodes: int
    status: str = ""  # Not in API; could be inferred
    tags: str = ""  # Semicolon-joined tag array
    read_count: int = 0  # Popularity: number of reads
    collect_count: int = 0  # Popularity: number of collections

    def to_csv_dict(self) -> dict:
        """Serialize to dict for csv.DictWriter"""
        return self.model_dump()


class ScraperState(BaseModel):
    """Persistent scraper state for resume capability"""

    last_page: int = 0
    total_collected: int = 0
    current_pass: int = 1
    collected_ids: list[str] = Field(
        default_factory=list
    )  # list (not set) for JSON compat
    start_time: Optional[datetime] = None
    last_activity: Optional[datetime] = None
    config_snapshot: dict = Field(default_factory=dict)
    completed: bool = False
    enriched_ids: list[str] = Field(default_factory=list)
