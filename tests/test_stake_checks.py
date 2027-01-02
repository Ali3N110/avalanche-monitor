"""Builder Hub vs P-Chain stake: real daily moves warn, gross errors and out-of-range reads fail."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from monitor import build as B  # noqa: E402
from monitor.validate import Report  # noqa: E402


def status(method, *a, **kw):
    rep = Report("2026-12-27")
    getattr(rep, method)("x", "", *a, **kw)
    return rep.checks[0]["status"]


class LiveComparison(unittest.TestCase):
    def test_thresholds(self):
        def s(b):
            return status("reconcile", 100.0, b, tol_pct=1.0, fail_pct=15.0)
        self.assertEqual([s(99.5), s(98.0), s(86.0), s(84.0)], ["pass", "warn", "warn", "fail"])

    def test_failed_run_of_2026_12_28_is_a_warning(self):
        self.assertEqual(status("reconcile", 36445090.92, 35893080.02, tol_pct=1.0, fail_pct=15.0), "warn")

    def test_validator_count(self):
        def s(b):
            return status("reconcile", 600, b, tol_pct=2.0, fail_pct=B.VALIDATORS_LIVE_FAIL_PCT)
        self.assertEqual([s(590), s(563), s(530)], ["pass", "warn", "fail"])   # 563: the largest real move, 6.2%

    def test_missing_value_still_fails(self):
        self.assertEqual(status("reconcile", None, 1.0, tol_pct=1.0, fail_pct=15.0), "fail")

    def test_checks_without_fail_pct_are_unchanged(self):
        self.assertEqual(status("reconcile", 100.0, 98.0, tol_pct=1.0), "fail")
        self.assertEqual(status("reconcile", 100.0, 98.0, tol_pct=1.0, hard=False), "warn")


class Range(unittest.TestCase):
    @staticmethod
    def check(*values, before=100.0, after=90.0):
        rep = Report("2027-01-01")
        rep.between("x", "", [("t", v, before, after) for v in values], tol_pct=1.0, fail_pct=15.0)
        return rep.checks[0]

    def s(self, *values, **kw):
        return self.check(*values, **kw)["status"]

    def test_inside_or_near_passes(self):
        self.assertEqual([self.s(95.0), self.s(100.5), self.s(89.5)], ["pass"] * 3)
        self.assertEqual(self.s(95.0, before=90.0, after=100.0), "pass")   # rising day

    def test_one_or_two_outside_warn_and_three_in_a_row_fail(self):
        self.assertEqual([self.s(88.0), self.s(95.0, 88.0, 88.0), self.s(88.0, 88.0, 88.0)], ["warn", "warn", "fail"])
        self.assertEqual(self.s(102.0, 88.0, 102.0), "fail")       # either side counts
        self.assertEqual(self.s(88.0, 88.0, 95.0), "pass")         # recovered

    def test_gross_gap_fails_at_once(self):
        self.assertEqual(self.s(95.0, 70.0), "fail")

    def test_failed_run_of_2027_01_02_is_a_warning(self):
        c = self.check(202099909.55, before=208389306.0, after=207600614.65)
        self.assertEqual((c["status"], c["diff_pct"]), ("warn", 2.6497))

    def test_no_reads_is_a_warning(self):
        self.assertEqual(self.s(), "warn")


class Reads(unittest.TestCase):
    HUB = {"2026-12-25": 1.0, "2026-12-26": 1.0, "2026-12-27": 1.0}

    def test_uses_recent_complete_days_and_never_today(self):
        reads = {d: {"at": d, "k": 1.0} for d in ("2026-12-25", "2026-12-26", "2026-12-27", "2026-12-28")}
        self.assertEqual([r[0] for r in B.checkable_reads(reads, "k", self.HUB, "2026-12-27")], ["2026-12-26", "2026-12-27"])

    def test_skips_old_reads_and_missing_values(self):
        reads = {"2026-12-26": {"at": "x", "k": 1.0}, "2026-12-27": {"at": "y"}}
        self.assertEqual(B.checkable_reads(reads, "k", self.HUB, "2027-01-10"), [])
        self.assertEqual(len(B.checkable_reads(reads, "k", self.HUB, "2026-12-27")), 1)

    def test_read_is_stored_once_per_day_and_capped(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(B, "CACHE", d):
            old = {f"2026-11-{i:02d}": {"total_stake": 1} for i in range(1, 31)}
            with open(os.path.join(d, "stake_reads.json"), "w") as f:
                json.dump(old, f)
            for total in (5.0, 6.0):
                r = B._record_stake_read(datetime(2026, 12, 28, 13, tzinfo=timezone.utc),
                                         {"total_stake": total, "delegated_stake": 2.0, "validators": 601})
            with open(os.path.join(d, "stake_reads.json")) as f:
                self.assertEqual(json.load(f), r)
        self.assertEqual((len(r), r["2026-12-28"]["total_stake"]), (30, 6.0))
        self.assertEqual(r["2026-12-28"]["validators"], 601)
        self.assertNotIn("2026-11-01", r)


if __name__ == "__main__":
    unittest.main()
