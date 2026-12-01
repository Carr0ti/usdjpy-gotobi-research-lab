"""Download and normalize Japan Cabinet Office holiday data."""

from __future__ import annotations

import csv
import io
from datetime import datetime
from pathlib import Path
from urllib.request import Request, urlopen


SOURCE_URL = (
    "https://www8.cao.go.jp/chosei/shukujitsu/syukujitsu.csv"
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = PROJECT_ROOT / "data" / "calendar" / "jp_public_holidays.csv"


def parse_official_date(value: str):
    """Parse the date format used in the Cabinet Office CSV."""
    value = value.strip()

    for date_format in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, date_format).date()
        except ValueError:
            pass

    raise ValueError(f"Unsupported official holiday date: {value}")


def main() -> None:
    request = Request(
        SOURCE_URL,
        headers={"User-Agent": "USDJPY-Gotobi-Research-Lab/0.1"},
    )

    with urlopen(request, timeout=30) as response:
        raw_data = response.read()

    decoded = None

    for encoding in ("cp932", "utf-8-sig"):
        try:
            decoded = raw_data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue

    if decoded is None:
        raise RuntimeError("Could not decode the official holiday CSV.")

    source_rows = list(csv.reader(io.StringIO(decoded)))

    normalized_rows: list[tuple[str, str]] = []

    for row in source_rows:
        if len(row) < 2:
            continue

        raw_date = row[0].strip()
        holiday_name = row[1].strip()

        if not raw_date or not holiday_name:
            continue

        try:
            parsed_date = parse_official_date(raw_date)
        except ValueError:
            # The first row is the Japanese column header.
            continue

        normalized_rows.append(
            (parsed_date.isoformat(), holiday_name)
        )

    if not normalized_rows:
        raise RuntimeError(
            "No holiday records were parsed. "
            "The Cabinet Office CSV format may have changed."
        )

    normalized_rows.sort(key=lambda item: item[0])

    years = {row[0][:4] for row in normalized_rows}

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)

    with OUTPUT_PATH.open(
        "w",
        encoding="utf-8",
        newline="",
    ) as handle:
        writer = csv.writer(handle)
        writer.writerow(["date", "name"])
        writer.writerows(normalized_rows)

    print(f"Source: {SOURCE_URL}")
    print(f"Downloaded records: {len(normalized_rows)}")
    print(f"Coverage: {min(years)}–{max(years)}")
    print(f"Saved: {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
