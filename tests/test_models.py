"""Tests for reelspy Pydantic models (BookItem, SeriesRecord, ScraperState)."""

import json
from datetime import datetime
from pathlib import Path

from reelspy.models import BookItem, SeriesRecord, ScraperState

FIXTURE_DIR = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# BookItem
# ---------------------------------------------------------------------------


def _load_raw_book(index: int = 0) -> dict:
    """Load a raw book dict from the fixture file."""
    data = json.loads((FIXTURE_DIR / "page1.json").read_text())
    return data["pageProps"]["tagBooks"]["books"][index]


class TestBookItem:
    def test_parse_from_raw_json(self):
        """BookItem parses _id alias and maps to id field."""
        raw = _load_raw_book(0)
        item = BookItem.model_validate(raw)
        assert item.id == "6581457df73df0115049b78a"
        assert item.book_title == "My Sweet Romance"
        assert item.book_pic == "https://img.reelshort.com/books/1.jpg"
        assert item.special_desc == "A sweet story about romance."
        assert item.book_genre == 1
        assert item.tag == ["Sweet Romance", "Drama"]
        assert item.chapter_count == 50
        assert item.read_count == 1200
        assert item.collect_count == 450

    def test_parse_second_item(self):
        """Verify another fixture book parses correctly."""
        raw = _load_raw_book(1)
        item = BookItem.model_validate(raw)
        assert item.id == "6581457df73df0115049b78b"
        assert item.book_title == "Playing Dumb"
        assert item.chapter_count == 80

    def test_extra_fields_ignored(self):
        """Fields not in the model are silently ignored."""
        raw = _load_raw_book(0)
        raw["unknown_field"] = "should_be_ignored"
        raw["another_unknown"] = {"nested": True}
        item = BookItem.model_validate(raw)
        # Should not raise; extra fields ignored
        assert item.id == "6581457df73df0115049b78a"
        assert not hasattr(item, "unknown_field")

    def test_defaults_for_optional_fields(self):
        """read_count and collect_count default to 0."""
        raw = _load_raw_book(0)
        del raw["read_count"]
        del raw["collect_count"]
        item = BookItem.model_validate(raw)
        assert item.read_count == 0
        assert item.collect_count == 0

    def test_special_desc_can_be_empty(self):
        """special_desc defaults to empty string."""
        raw = _load_raw_book(0)
        raw["special_desc"] = ""
        item = BookItem.model_validate(raw)
        assert item.special_desc == ""

    def test_model_dump_uses_id_not_underscore_id(self):
        """model_dump() outputs 'id' key, not '_id'."""
        raw = _load_raw_book(0)
        item = BookItem.model_validate(raw)
        dumped = item.model_dump()
        assert "id" in dumped
        assert "_id" not in dumped
        assert dumped["id"] == "6581457df73df0115049b78a"

    def test_model_dump_by_alias_uses_underscore_id(self):
        """model_dump(by_alias=True) outputs '_id' key."""
        raw = _load_raw_book(0)
        item = BookItem.model_validate(raw)
        dumped = item.model_dump(by_alias=True)
        assert "_id" in dumped
        assert dumped["_id"] == "6581457df73df0115049b78a"


# ---------------------------------------------------------------------------
# SeriesRecord
# ---------------------------------------------------------------------------


class TestSeriesRecord:
    def test_construct(self):
        """SeriesRecord can be constructed with all fields."""
        record = SeriesRecord(
            title="Test Series",
            url="https://www.reelshort.com/detail/abc123",
            cover_image_url="https://img.reelshort.com/cover.jpg",
            description="A test series.",
            genre="Romance",
            num_episodes=50,
            status="ongoing",
            tags="Romance,Drama",
            read_count=100,
            collect_count=50,
        )
        assert record.title == "Test Series"
        assert record.url == "https://www.reelshort.com/detail/abc123"
        assert record.num_episodes == 50
        assert record.tags == "Romance,Drama"
        assert record.read_count == 100
        assert record.collect_count == 50

    def test_to_csv_dict(self):
        """to_csv_dict returns a serializable dict with all fields."""
        record = SeriesRecord(
            title="Test",
            url="https://www.reelshort.com/detail/x",
            cover_image_url="https://img.reelshort.com/c.jpg",
            num_episodes=10,
        )
        d = record.to_csv_dict()
        assert d["title"] == "Test"
        assert d["url"] == "https://www.reelshort.com/detail/x"
        assert d["num_episodes"] == 10
        assert d["description"] == ""
        assert d["status"] == ""
        assert d["tags"] == ""
        assert d["read_count"] == 0
        assert d["collect_count"] == 0
        assert list(d.keys()) == list(SeriesRecord.model_fields.keys())

    def test_defaults(self):
        """Optional string fields default to empty string."""
        record = SeriesRecord(
            title="Minimal",
            url="https://www.reelshort.com/detail/m",
            cover_image_url="https://img.reelshort.com/m.jpg",
            num_episodes=1,
        )
        assert record.description == ""
        assert record.genre == ""
        assert record.status == ""
        assert record.tags == ""
        assert record.read_count == 0
        assert record.collect_count == 0

    def test_model_fields_order_matches_csv_columns(self):
        """Field order matches the expected CSV column order."""
        fields = list(SeriesRecord.model_fields.keys())
        expected = [
            "title",
            "url",
            "cover_image_url",
            "description",
            "genre",
            "num_episodes",
            "status",
            "tags",
            "read_count",
            "collect_count",
        ]
        assert fields == expected


# ---------------------------------------------------------------------------
# ScraperState
# ---------------------------------------------------------------------------


class TestScraperState:
    def test_construct(self):
        """ScraperState can be constructed with all fields."""
        now = datetime.now()
        state = ScraperState(
            last_page=10,
            total_collected=120,
            collected_ids=["a", "b", "c"],
            start_time=now,
            last_activity=now,
            config_snapshot={"max_items": 0},
        )
        assert state.last_page == 10
        assert state.total_collected == 120
        assert state.current_pass == 1
        assert state.collected_ids == ["a", "b", "c"]
        assert state.start_time == now
        assert state.config_snapshot == {"max_items": 0}

    def test_defaults(self):
        """Default state has zero values and empty lists."""
        state = ScraperState()
        assert state.last_page == 0
        assert state.total_collected == 0
        assert state.collected_ids == []
        assert state.start_time is None
        assert state.last_activity is None
        assert state.config_snapshot == {}

    def test_round_trip_serialization(self):
        """State survives model_dump -> model_validate round-trip."""
        now = datetime.now()
        original = ScraperState(
            last_page=5,
            total_collected=60,
            collected_ids=["x", "y", "z"],
            start_time=now,
            last_activity=now,
            config_snapshot={"base_url": "https://example.com"},
        )
        dumped = original.model_dump(mode="json")
        restored = ScraperState.model_validate(dumped)
        assert restored.last_page == original.last_page
        assert restored.total_collected == original.total_collected
        assert restored.collected_ids == original.collected_ids
        assert restored.config_snapshot == original.config_snapshot
        # Datetimes survive round-trip as ISO strings
        assert restored.start_time == original.start_time
        assert restored.last_activity == original.last_activity

    def test_serialization_excludes_none(self):
        """None datetime fields are excluded from dict when mode='json'."""
        state = ScraperState(last_page=3)
        dumped = state.model_dump(mode="json")
        assert dumped["last_page"] == 3
        assert "start_time" not in dumped or dumped["start_time"] is None
