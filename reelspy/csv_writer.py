import csv
from pathlib import Path
from typing import Sequence

from reelspy.models import SeriesRecord


def init_csv(path: str | Path, columns: list[str]) -> bool:
    """Create CSV file with header if it doesn't exist.

    Args:
        path: Output CSV file path
        columns: Column names (fieldnames for DictWriter)

    Returns:
        True if header was written (file was new), False if file already existed
    """
    p = Path(path)
    if p.exists():
        return False

    p.parent.mkdir(parents=True, exist_ok=True)

    with p.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns, delimiter=";")
        writer.writeheader()

    return True


def append_rows(path: str | Path, rows: Sequence[SeriesRecord]) -> int:
    """Append rows to CSV file, flushing immediately.

    Args:
        path: Output CSV file path
        rows: Records to append

    Returns:
        Number of rows written
    """
    if not rows:
        return 0

    fieldnames = list(SeriesRecord.model_fields.keys())

    with open(path, "a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, delimiter=";")
        for row in rows:
            writer.writerow(row.to_csv_dict())
        f.flush()

    return len(rows)
