
#!/usr/bin/env python3
"""Automatic, resumable USDJPY historical data collection."""

from __future__ import annotations

import csv
import hashlib
import os
import subprocess
import tarfile
import tempfile
import time

from datetime import date, timedelta
from pathlib import Path


REPOSITORY = os.environ["GITHUB_REPOSITORY"]
BRANCH = os.environ["GITHUB_REF_NAME"]
TOKEN = os.environ["GH_TOKEN"]

WORKFLOW_FILE = ".github/workflows/dukascopy-auto-collection.yml"
PACKAGE = "dukascopy-node@1.52.0"

# Exclusive end date: the current UTC day is deliberately excluded.
END_DATE = date(2026, 12, 4)

# Leave time for packaging, uploads and automatic continuation.
BUDGET_SECONDS = 330 * 60
MIN_REMAINING_SECONDS = 15 * 60

MAX_RELEASE_ASSET_BYTES = 1_900_000_000

TIMEFRAMES = [
    "tick",
    "s1",
    "m1",
    "m5",
    "m15",
    "m30",
    "h1",
    "h4",
    "d1",
    "mn1",
]

START_DATES = {
    "tick": date(2003, 5, 4),
    "s1": date(2003, 5, 4),
    "m1": date(2003, 5, 4),
    "m5": date(2003, 5, 4),
    "m15": date(2003, 5, 4),
    "m30": date(2003, 5, 4),
    "h1": date(2003, 5, 4),
    "h4": date(2003, 5, 4),
    "d1": date(1986, 2, 10),
    "mn1": date(1986, 2, 10),
}

CHUNK_DAYS = {
    "tick": 7,
    "s1": 7,
    "m1": 31,
    "m5": 31,
    "m15": 31,
    "m30": 31,
    "h1": 365,
    "h4": 365,
    "d1": 365,
    "mn1": 365,
}


def gh(args, check=True, capture=False):
    env = os.environ.copy()
    env["GH_TOKEN"] = TOKEN

    return subprocess.run(
        ["gh", *args],
        check=check,
        text=True,
        stdout=subprocess.PIPE if capture else None,
        stderr=subprocess.PIPE if capture else None,
        env=env,
    )


def release_tag(timeframe, chunk_start):
    return f"usdjpy-data-{timeframe}-{chunk_start.year}"


def ensure_release(tag, title):
    found = gh(
        ["release", "view", tag, "--repo", REPOSITORY],
        check=False,
        capture=True,
    )

    if found.returncode != 0:
        gh([
            "release",
            "create",
            tag,
            "--title",
            title,
            "--notes",
            "Automated USDJPY historical data collection. "
            "Assets are partitioned by timeframe and date.",
            "--repo",
            REPOSITORY,
        ])


def release_has_asset(tag, asset_name):
    result = gh([
        "release",
        "view",
        tag,
        "--json",
        "assets",
        "--jq",
        ".assets[].name",
        "--repo",
        REPOSITORY,
    ], check=False, capture=True)

    if result.returncode != 0:
        return False

    return asset_name in result.stdout.splitlines()


def chunk_end(timeframe, start):
    proposed = min(
        start + timedelta(days=CHUNK_DAYS[timeframe]),
        END_DATE,
    )

    next_year = date(start.year + 1, 1, 1)

    return min(proposed, next_year)


def next_task(timeframe, cursor):
    index = TIMEFRAMES.index(timeframe)

    while index < len(TIMEFRAMES):
        tf = TIMEFRAMES[index]

        if tf == timeframe:
            start = max(cursor, START_DATES[tf])
        else:
            start = START_DATES[tf]

        if start < END_DATE:
            return tf, start

        index += 1

    return None


def dispatch_next(task, attempt=0):
    if task is None:
        print("All configured timeframes reached the collection end date.")
        return

    tf, cursor = task

    print(
        f"Queueing next run: "
        f"timeframe={tf}, cursor_date={cursor.isoformat()}"
    )

    gh([
        "workflow",
        "run",
        WORKFLOW_FILE,
        "--repo",
        REPOSITORY,
        "--ref",
        BRANCH,
        "-f",
        f"timeframe={tf}",
        "-f",
        f"cursor_date={cursor.isoformat()}",
        "-f",
        f"attempt={attempt}",
    ])


def run_cli(timeframe, start, end, side, out_dir, timeout):
    filename = (
        f"usdjpy-{timeframe}-{side}-"
        f"{start.isoformat()}-to-{end.isoformat()}"
    )

    out_dir.mkdir(parents=True, exist_ok=True)

    command = [
        "npx",
        "--yes",
        PACKAGE,
        "-i",
        "usdjpy",
        "-from",
        start.isoformat(),
        "-to",
        end.isoformat(),
        "-t",
        timeframe,
        "-p",
        side,
        "-f",
        "csv",
        "-dir",
        str(out_dir),
        "-fn",
        filename,
        "-v",
        "--flats",
        "--batch-size",
        "5",
        "--batch-pause",
        "2000",
        "--retries",
        "3",
        "--rate-limit-retries",
        "3",
    ]

    print("Running:", " ".join(command))

    subprocess.run(
        command,
        check=True,
        timeout=max(60, timeout),
    )


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as stream:
        for block in iter(
            lambda: stream.read(1024 * 1024),
            b"",
        ):
            digest.update(block)

    return digest.hexdigest()


def record_failure(tag, timeframe, start, end, error):
    ensure_release(tag, f"USDJPY {timeframe} {start.year}")

    with tempfile.TemporaryDirectory(
        prefix="usdjpy-failure-"
    ) as tmp:
        folder = Path(tmp)

        gh([
            "release",
            "download",
            tag,
            "--pattern",
            "failed-chunks.csv",
            "--dir",
            str(folder),
            "--repo",
            REPOSITORY,
        ], check=False, capture=True)

        report = folder / "failed-chunks.csv"
        new_file = not report.exists()

        with report.open(
            "a",
            newline="",
            encoding="utf-8",
        ) as stream:
            writer = csv.writer(stream)

            if new_file:
                writer.writerow([
                    "timeframe",
                    "start_utc",
                    "end_exclusive_utc",
                    "error",
                ])

            writer.writerow([
                timeframe,
                start.isoformat(),
                end.isoformat(),
                error[:500],
            ])

        gh([
            "release",
            "upload",
            tag,
            str(report),
            "--repo",
            REPOSITORY,
            "--clobber",
        ])


def collect_chunk(timeframe, start, end, deadline):
    """Return success, failed, or timeout."""

    with tempfile.TemporaryDirectory(
        prefix=f"usdjpy-{timeframe}-"
    ) as tmp:
        root = Path(tmp) / "data"
        root.mkdir()

        # Tick data always contains both bid and ask.
        sides = ["bid"] if timeframe == "tick" else ["bid", "ask"]

        try:
            for side in sides:
                # Preserve ten minutes for packaging and upload.
                remaining = int(
                    deadline - time.monotonic() - 600
                )

                if remaining < 60:
                    print("Insufficient time; resume this chunk next run.")
                    return "timeout"

                run_cli(
                    timeframe,
                    start,
                    end,
                    side,
                    root / timeframe / side,
                    remaining,
                )

        except subprocess.TimeoutExpired:
            print("Chunk timed out; resume from the same date.")
            return "timeout"

        except subprocess.CalledProcessError as exc:
            message = f"Downloader exited with status {exc.returncode}"

            print(message)

            record_failure(
                release_tag(timeframe, start),
                timeframe,
                start,
                end,
                message,
            )

            return "failed"

        csv_files = sorted(root.rglob("*.csv"))

        if not csv_files:
            record_failure(
                release_tag(timeframe, start),
                timeframe,
                start,
                end,
                "Downloader produced no CSV files",
            )
            return "failed"

        sums = root / "SHA256SUMS.txt"

        with sums.open("w", encoding="utf-8") as stream:
            for file in csv_files:
                stream.write(
                    f"{sha256(file)}  "
                    f"{file.relative_to(root).as_posix()}\n"
                )

        csv_bytes = sum(
            file.stat().st_size for file in csv_files
        )

        manifest = root / "collection-manifest.txt"

        manifest.write_text(
            "\n".join([
                "instrument=usdjpy",
                "source=Dukascopy",
                f"downloader={PACKAGE}",
                f"timeframe={timeframe}",
                f"start_inclusive_utc={start.isoformat()}",
                f"end_exclusive_utc={end.isoformat()}",
                (
                    "tick_prices=bid_and_ask"
                    if timeframe == "tick"
                    else "candle_prices=bid_and_ask"
                ),
                "volumes=included",
                "zero_volume_candles=included",
                f"csv_file_count={len(csv_files)}",
                f"csv_total_bytes={csv_bytes}",
            ]) + "\n",
            encoding="utf-8",
        )

        archive = Path(tmp) / (
            f"usdjpy-{timeframe}-"
            f"{start.isoformat()}-to-{end.isoformat()}.tar.gz"
        )

        with tarfile.open(archive, "w:gz") as tar:
            tar.add(
                root,
                arcname=(
                    f"usdjpy-{timeframe}-"
                    f"{start.isoformat()}-to-{end.isoformat()}"
                ),
            )

        if archive.stat().st_size >= MAX_RELEASE_ASSET_BYTES:
            record_failure(
                release_tag(timeframe, start),
                timeframe,
                start,
                end,
                f"Archive too large: {archive.stat().st_size} bytes",
            )
            return "failed"

        tag = release_tag(timeframe, start)

        ensure_release(
            tag,
            f"USDJPY {timeframe} {start.year}",
        )

        gh([
            "release",
            "upload",
            tag,
            str(archive),
            "--repo",
            REPOSITORY,
            "--clobber",
        ])

        print(
            f"Uploaded {archive.name} "
            f"({archive.stat().st_size:,} bytes), "
            f"{len(csv_files)} CSV file(s)."
        )

        return "success"


def main():
    timeframe = os.environ["INPUT_TIMEFRAME"]

    cursor = date.fromisoformat(
        os.environ["INPUT_CURSOR_DATE"]
    )

    attempt = int(
        os.environ.get("INPUT_ATTEMPT", "0")
    )

    if timeframe not in TIMEFRAMES:
        raise SystemExit(f"Unsupported timeframe: {timeframe}")

    task = next_task(timeframe, cursor)

    if task is None:
        dispatch_next(None)
        return

    timeframe, cursor = task

    deadline = time.monotonic() + BUDGET_SECONDS

    while cursor < END_DATE:
        remaining = int(deadline - time.monotonic())

        if remaining < MIN_REMAINING_SECONDS:
            dispatch_next((timeframe, cursor), attempt)
            return

        end = chunk_end(timeframe, cursor)

        expected_asset = (
            f"usdjpy-{timeframe}-"
            f"{cursor.isoformat()}-to-{end.isoformat()}.tar.gz"
        )

        tag = release_tag(timeframe, cursor)

        if release_has_asset(tag, expected_asset):
            print(f"Already stored; skipping {expected_asset}")
            cursor = end
            continue

        print(f"\n=== {timeframe}: [{cursor}, {end}) ===")

        result = collect_chunk(
            timeframe,
            cursor,
            end,
            deadline,
        )

        if result == "timeout":
            dispatch_next((timeframe, cursor), attempt)
            return

        if result == "failed" and attempt < 2:
            print(
                f"Retrying in a new workflow run "
                f"(attempt {attempt + 2}/3)."
            )

            dispatch_next((timeframe, cursor), attempt + 1)
            return

        # Failed chunks after three attempts remain in failed-chunks.csv.
        cursor = end
        attempt = 0

    # Automatically move to the next timeframe.
    index = TIMEFRAMES.index(timeframe)

    if index + 1 < len(TIMEFRAMES):
        following = TIMEFRAMES[index + 1]

        dispatch_next((
            following,
            START_DATES[following],
        ))

    else:
        print("Collection pass finished for all timeframes.")


if __name__ == "__main__":
    main()
