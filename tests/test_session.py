"""Tests for reelspy session state persistence (load_state, save_state, merge_collected_ids)."""

import json

import pytest

from reelspy.models import ScraperState
from reelspy.session_state import load_state, save_state, merge_collected_ids


# ---------------------------------------------------------------------------
# load_state
# ---------------------------------------------------------------------------


class TestLoadState:
    def test_missing_file(self, tmp_path):
        """load_state returns None when the file does not exist."""
        path = tmp_path / "nonexistent.json"
        assert not path.exists()
        result = load_state(path)
        assert result is None

    def test_corrupted_json(self, tmp_path):
        """load_state returns None when the file contains invalid JSON."""
        path = tmp_path / "corrupted.json"
        path.write_text("{bad json}", encoding="utf-8")
        result = load_state(path)
        assert result is None

    def test_empty_file(self, tmp_path):
        """load_state returns None for an empty file."""
        path = tmp_path / "empty.json"
        path.write_text("", encoding="utf-8")
        result = load_state(path)
        assert result is None

    def test_valid_state(self, tmp_path):
        """load_state returns a ScraperState for valid JSON."""
        path = tmp_path / "valid.json"
        data = {
            "last_page": 7,
            "total_collected": 84,
            "collected_ids": ["a", "b", "c"],
        }
        path.write_text(json.dumps(data), encoding="utf-8")
        result = load_state(path)
        assert result is not None
        assert isinstance(result, ScraperState)
        assert result.last_page == 7
        assert result.total_collected == 84
        assert result.collected_ids == ["a", "b", "c"]

    def test_valid_state_with_datetime(self, tmp_path):
        """load_state handles datetime fields in the JSON."""
        path = tmp_path / "with_dt.json"
        data = {
            "last_page": 1,
            "total_collected": 12,
            "collected_ids": [],
            "start_time": "2026-06-29T12:00:00",
            "last_activity": "2026-06-29T12:00:05",
        }
        path.write_text(json.dumps(data), encoding="utf-8")
        result = load_state(path)
        assert result is not None
        assert result.start_time is not None
        assert result.last_activity is not None
        assert result.start_time.isoformat().startswith("2026-06-29T12:00:00")

    def test_none_on_validation_failure(self, tmp_path):
        """load_state returns None when JSON parses but fails model validation."""
        path = tmp_path / "bad_type.json"
        # last_page should be int but we give a string
        data = {"last_page": "not_an_int"}
        path.write_text(json.dumps(data), encoding="utf-8")
        result = load_state(path)
        assert result is None


# ---------------------------------------------------------------------------
# save_state
# ---------------------------------------------------------------------------


class TestSaveState:
    def test_writes_file(self, tmp_path):
        """save_state writes a JSON file to disk."""
        path = tmp_path / "state.json"
        state = ScraperState(last_page=3, total_collected=36)
        save_state(path, state)
        assert path.exists()
        content = json.loads(path.read_text(encoding="utf-8"))
        assert content["last_page"] == 3
        assert content["total_collected"] == 36

    def test_creates_parent_directory(self, tmp_path):
        """save_state creates parent directories if they don't exist."""
        path = tmp_path / "subdir" / "nested" / "state.json"
        state = ScraperState(last_page=1)
        save_state(path, state)
        assert path.exists()

    def test_overwrites_existing(self, tmp_path):
        """save_state overwrites an existing state file."""
        path = tmp_path / "overwrite.json"
        path.write_text(json.dumps({"last_page": 1}), encoding="utf-8")
        state = ScraperState(last_page=99)
        save_state(path, state)
        content = json.loads(path.read_text(encoding="utf-8"))
        assert content["last_page"] == 99

    def test_round_trip(self, tmp_path):
        """State saved and loaded retains all values."""
        path = tmp_path / "rt.json"
        original = ScraperState(
            last_page=10,
            total_collected=200,
            collected_ids=["id1", "id2"],
        )
        save_state(path, original)
        loaded = load_state(path)
        assert loaded is not None
        assert loaded.last_page == original.last_page
        assert loaded.total_collected == original.total_collected
        assert loaded.collected_ids == original.collected_ids


# ---------------------------------------------------------------------------
# merge_collected_ids
# ---------------------------------------------------------------------------


class TestMergeCollectedIds:
    def test_both_empty(self):
        """Merging two empty lists returns an empty list."""
        assert merge_collected_ids([], []) == []

    def test_one_empty(self):
        """Merging with one empty list returns the other sorted."""
        result = merge_collected_ids(["b", "a"], [])
        assert result == ["a", "b"]

    def test_no_overlap(self):
        """Merging disjoint lists returns sorted union."""
        result = merge_collected_ids(["a", "b"], ["c", "d"])
        assert result == ["a", "b", "c", "d"]

    def test_with_overlap(self):
        """Duplicates are removed in the merged result."""
        result = merge_collected_ids(["a", "b", "c"], ["b", "c", "d"])
        assert result == ["a", "b", "c", "d"]

    def test_identical(self):
        """Merging identical lists returns sorted unique set."""
        result = merge_collected_ids(["c", "a", "b"], ["a", "b", "c"])
        assert result == ["a", "b", "c"]

    def test_all_duplicates(self):
        """All items in both lists are duplicates."""
        result = merge_collected_ids(["x", "y"], ["x", "y"])
        assert result == ["x", "y"]

    def result_is_sorted(self):
        """Result is always sorted lexicographically."""
        result = merge_collected_ids(["z", "a"], ["m", "b"])
        assert result == ["a", "b", "m", "z"]
