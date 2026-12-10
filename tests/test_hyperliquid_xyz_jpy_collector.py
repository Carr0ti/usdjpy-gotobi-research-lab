import unittest
from scripts.hyperliquid_xyz_jpy_collector import find_jpy, fee_estimate, book_cost, session_flags

class CollectorTests(unittest.TestCase):
    def test_find_jpy(self):
        i, market = find_jpy([{"name":"BTC"},{"name":"JPY","szDecimals":0}])
        self.assertEqual(i, 1)
        self.assertEqual(market["name"], "JPY")

    def test_missing_jpy_fails_closed(self):
        with self.assertRaises(RuntimeError):
            find_jpy([{"name":"GOLD"}])

    def test_growth_mode_fee_formula(self):
        rate, _ = fee_estimate({"deployerFeeScale":1,"growthMode":True})
        self.assertAlmostEqual(rate, 0.00009)

    def test_fee_unknown_when_config_missing(self):
        rate, note = fee_estimate({"name":"xyz"})
        self.assertIsNone(rate)
        self.assertIn("unknown", note)

    def test_snapshot_book_walk(self):
        book = {"levels":[[{"px":"0.0063","sz":"1000000"}],
                           [{"px":"0.0064","sz":"1000000"}]]}
        result = book_cost(book, 500, "buy", 0.00009)
        self.assertEqual(result["status"], "filled_in_snapshot")
        self.assertAlmostEqual(result["estimated_fee_usd"], 0.045, places=6)

    def test_insufficient_depth(self):
        book = {"levels":[[{"px":"0.0063","sz":"1000"}],
                           [{"px":"0.0064","sz":"1000"}]]}
        result = book_cost(book, 500, "buy", 0.00009)
        self.assertEqual(result["status"], "insufficient_visible_depth")
        self.assertIsNone(result["estimated_fee_usd"])

    def test_weekend_flag(self):
        # 2026-12-12 12:00 UTC is Saturday.
        flags = session_flags(1797076800000)
        self.assertTrue(flags["utc_weekend_calendar_day"])

if __name__ == "__main__":
    unittest.main()
