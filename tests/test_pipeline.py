import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from monitor import series as S  # noqa: E402
from monitor import units as U  # noqa: E402
from monitor.sources.cchain import daily_from_boundaries  # noqa: E402
from monitor.sources.external import parse_upgrades  # noqa: E402
from monitor.validate import Report, diff_pct  # noqa: E402


class Units(unittest.TestCase):
    def test_navax(self):
        self.assertEqual(U.navax_to_avax(1_000_000_000), 1.0)
        self.assertEqual(U.navax_to_avax("2000000000000000"), 2_000_000.0)
        self.assertAlmostEqual(U.navax_to_avax(187577580156450300), 187577580.1564503, places=6)

    def test_wei(self):
        self.assertEqual(U.wei_to_avax(10 ** 18), 1.0)
        self.assertEqual(U.wei_to_avax("0xde0b6b3a7640000"), 1.0)
        # exact for values past float integer precision
        self.assertEqual(U.wei_to_avax(5227618376885193000000000), 5227618.376885193)

    def test_wei_to_navax(self):
        self.assertEqual(U.wei_to_navax(7_500_000_150), 7.50000015)
        self.assertEqual(U.wei_to_navax("0x1bf08eb00"), 7.5)

    def test_hex(self):
        self.assertEqual(U.hex_to_int("0x62bfc04"), 103545860)
        with self.assertRaises(ValueError):
            U.hex_to_int("123")

    def test_token_decimals(self):
        self.assertEqual(U.token_amount(232421698549146, 6), 232421698.549146)
        self.assertEqual(U.token_amount("0x0f4240", 6), 1.0)
        self.assertEqual(U.token_amount(10 ** 18, 18), 1.0)
        with self.assertRaises(ValueError):
            U.token_amount(1, -1)


class Series(unittest.TestCase):
    def test_last_complete_day(self):
        now = datetime(2026, 12, 19, 0, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(S.last_complete_day(now), "2026-12-18")
        now = datetime(2026, 12, 19, 23, 59, 59, tzinfo=timezone.utc)
        self.assertEqual(S.last_complete_day(now), "2026-12-18")

    def test_utc_day_seconds_and_ms(self):
        self.assertEqual(S.utc_day(1797552000), "2026-12-18")
        self.assertEqual(S.utc_day(1797552000000), "2026-12-18")
        self.assertEqual(S.utc_day(1797638399), "2026-12-18")

    def test_cut_excludes_incomplete_day(self):
        s = {"2026-12-17": 1, "2026-12-18": 2, "2026-12-19": 3}
        self.assertEqual(S.cut(s, "2026-12-18"), {"2026-12-17": 1, "2026-12-18": 2})

    def test_gaps_and_fill(self):
        p = {"2026-01-01": 1, "2026-01-03": 3, "2026-01-05": 5}
        q = {"2026-01-02": 20}
        self.assertEqual(S.gaps(p), ["2026-01-02", "2026-01-04"])
        f, filled, missing = S.fill_gaps(p, q)
        self.assertEqual(filled, ["2026-01-02"])
        self.assertEqual(missing, ["2026-01-04"])
        self.assertEqual(f["2026-01-02"], 20)

    def test_diff_cumulative_skips_gaps(self):
        c = {"2026-01-01": 10, "2026-01-02": 15, "2026-01-04": 30}
        self.assertEqual(S.diff_cumulative(c), {"2026-01-02": 5})

    def test_weekly_only_complete_weeks(self):
        # 2026-12-07 is a Monday. 7 full days + a partial week.
        s = {S.add_days("2026-12-07", i): 1 for i in range(10)}
        w = S.weekly(s)
        self.assertEqual(w, {"2026-12-07": 7})
        self.assertEqual(S.weekly(s, "mean"), {"2026-12-07": 1})

    def test_window(self):
        s = {S.add_days("2026-01-01", i): i for i in range(10)}
        self.assertEqual(S.window_sum(s, "2026-01-10", 3), 7 + 8 + 9)
        self.assertIsNone(S.window_sum(s, "2026-01-02", 5))  # incomplete window -> None, never a partial sum
        self.assertEqual(S.window_mean(s, "2026-01-10", 2), 8.5)

    def test_ratio_of_sums_not_mean_of_ratios(self):
        num = {"a": 1.0, "b": 100.0}
        den = {"a": 1.0, "b": 1000.0}
        self.assertAlmostEqual(S.ratio_of_sums(num, den, ["a", "b"]), 101 / 1001)

    def test_pct_change(self):
        self.assertEqual(S.pct_change(110, 100), 10.0)
        self.assertIsNone(S.pct_change(1, 0))
        self.assertIsNone(S.pct_change(None, 1))

    def test_jumps(self):
        s = {"2026-01-01": 100, "2026-01-02": 1500, "2026-01-03": 1400}
        self.assertEqual([j[0] for j in S.jumps(s)], ["2026-01-02"])

    def test_cumulative(self):
        self.assertEqual(S.cumulative({"b": 2, "a": 1}), {"a": 1, "b": 3})


class Boundaries(unittest.TestCase):
    def test_daily_from_boundaries(self):
        cache = {"2026-12-16": [100, str(10 * 10 ** 18)], "2026-12-17": [150, str(12 * 10 ** 18)],
                 "2026-12-18": [190, str(15 * 10 ** 18)], "2026-12-20": [300, str(20 * 10 ** 18)]}
        blocks, burn = daily_from_boundaries(cache, ["2026-12-16", "2026-12-17", "2026-12-18"])
        self.assertEqual(blocks, {"2026-12-16": 50, "2026-12-17": 40})  # 12-18 needs 12-19, which is missing
        self.assertEqual(burn, {"2026-12-16": 2 * 10 ** 18, "2026-12-17": 3 * 10 ** 18})

    def test_null_balance_skipped(self):
        cache = {"2020-09-23": [1, None], "2020-09-24": [5, None], "2020-09-25": [9, "100"]}
        blocks, burn = daily_from_boundaries(cache, ["2020-09-23", "2020-09-24"])
        self.assertEqual(blocks, {"2020-09-23": 4, "2020-09-24": 4})
        self.assertEqual(burn, {})


class Validation(unittest.TestCase):
    def test_diff_pct(self):
        self.assertEqual(diff_pct(100, 100), 0.0)
        self.assertAlmostEqual(diff_pct(99, 100), 1.0)
        self.assertIsNone(diff_pct(None, 1))

    def test_compare_series_fails_on_missing_or_over(self):
        r = Report("2026-01-02")
        r.compare_series("x", "x", {"a": 100, "b": 100}, {"a": 100.5, "b": 100}, ["a", "b"], tol_pct=1.0)
        self.assertFalse(r.failed())
        r.compare_series("y", "y", {"a": 100}, {"a": 103}, ["a"], tol_pct=1.0)
        self.assertTrue(r.failed())
        r2 = Report("2026-01-02")
        r2.compare_series("z", "z", {"a": 1}, {}, ["a"], tol_pct=1.0)
        self.assertTrue(r2.failed())

    def test_soft_check_never_fails(self):
        r = Report("2026-01-02")
        r.reconcile("s", "s", 1, 2, tol_pct=1.0, hard=False)
        self.assertFalse(r.failed())
        self.assertEqual(r.checks[0]["status"], "warn")

    def test_recent_jump_fails(self):
        r = Report("2026-01-10")
        r.flag_jumps("t", {"2026-01-08": 100, "2026-01-09": 5000})
        self.assertTrue(r.failed())


class Upgrades(unittest.TestCase):
    SRC = """
var (
	Mainnet = Config{
		ApricotPhase1Time:            time.Date(2021, time.March, 31, 14, 0, 0, 0, time.UTC),
		ApricotPhasePre6Time:         time.Date(2022, time.September, 5, 1, 30, 0, 0, time.UTC),
		EtnaTime:                  time.Date(2024, time.December, 16, 17, 0, 0, 0, time.UTC),
		IglooTime:                 UnscheduledActivationTime,
	}
	Fuji = Config{
		EtnaTime:                  time.Date(2024, time.November, 25, 16, 0, 0, 0, time.UTC),
	}
)
"""

    def test_parse(self):
        u = parse_upgrades(self.SRC)
        self.assertEqual([x["name"] for x in u], ["Apricot Phase 1", "Etna"])
        self.assertEqual(u[1]["time"], "2024-12-16T17:00:00Z")


if __name__ == "__main__":
    unittest.main()
