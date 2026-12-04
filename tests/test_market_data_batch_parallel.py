"""Tests for concurrent legacy-hour downloading."""
from __future__ import annotations

import threading
import time
from datetime import date

from gotobi_lab.market_data import batch, historical


def test_legacy_hour_fetches_run_concurrently_with_worker_limit(
    tmp_path,
    monkeypatch,
):
    db = historical.connect_database(tmp_path / "parallel.sqlite3")
    day = date(2003, 1, 20)

    active = 0
    maximum_active = 0
    lock = threading.Lock()

    def fake_fetch(url):
        nonlocal active, maximum_active

        with lock:
            active += 1
            maximum_active = max(maximum_active, active)

        time.sleep(0.04)

        with lock:
            active -= 1

        return b"test", "downloaded", 200, None

    monkeypatch.setattr(batch, "fetch_payload_once", fake_fetch)

    fetcher, close_fetcher = batch.make_parallel_fetcher(
        db,
        day,
        max_workers=6,
    )

    try:
        urls = [historical._hourly_url(day, hour) for hour in range(24)]

        # The first call starts the bounded concurrent hourly requests.
        for url in urls:
            result = fetcher(url)
            assert result[1] == "downloaded"

        assert maximum_active > 1
        assert maximum_active <= 6
    finally:
        close_fetcher()
        db.close()
