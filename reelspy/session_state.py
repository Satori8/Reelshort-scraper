"""Session state persistence for scraper resume capability.

Saves/loads ScraperState to/from JSON atomically so the scraper
can resume from the last checkpoint after a crash or Ctrl+C.
"""

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

from reelspy.models import ScraperState


def load_state(path: str | Path) -> Optional[ScraperState]:
    """Load scraper state from a JSON file.

    Args:
        path: Path to the state JSON file

    Returns:
        ScraperState if file exists and is valid, None otherwise
    """
    path = Path(path)
    if not path.exists():
        return None

    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
        return ScraperState.model_validate(data)
    except Exception:
        return None


def save_state(path: str | Path, state: ScraperState) -> None:
    """Save scraper state atomically via temp file + rename.

    Prevents corruption from crashes during write.

    Args:
        path: Path to the state JSON file
        state: Current scraper state to persist
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    serialized = state.model_dump(mode="json", exclude_none=True)
    content = json.dumps(serialized, ensure_ascii=False, indent=2)

    fd, tmp_path = tempfile.mkstemp(
        suffix=".tmp",
        prefix="scraper_state_",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, str(path))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def merge_collected_ids(existing: list[str], new: list[str]) -> list[str]:
    """Merge two lists of collected IDs, deduplicating.

    Args:
        existing: Previously collected IDs
        new: Newly collected IDs

    Returns:
        Deduplicated sorted list
    """
    return sorted(set(existing) | set(new))
