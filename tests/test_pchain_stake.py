"""Validator list vs getTotalStake: exact match first, small gap accepted, large gap stops the build."""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))

from monitor.sources import pchain  # noqa: E402
from monitor.validate import Report  # noqa: E402

AVAX = 10 ** 9
TOTAL = 227_308_773 * AVAX


def fake_rpc(gaps):
    """One gap (nAVAX, list minus getTotalStake) per attempt."""
    state = {"i": -1, "calls": 0}

    def rpc(url, method, params=None):
        if method == "platform.getCurrentValidators":
            return {"validators": [{"weight": str(TOTAL - 5 * AVAX), "delegatorWeight": str(5 * AVAX)}]}
        if state["calls"] % 2 == 0:
            state["i"] += 1
        state["calls"] += 1
        return {"weight": str(TOTAL - gaps[state["i"]])}
    return rpc, state


class StakeConsistency(unittest.TestCase):
    def run_with(self, gaps):
        rpc, state = fake_rpc(gaps)
        with mock.patch.object(pchain, "rpc", rpc), mock.patch.object(pchain.time, "sleep"):
            try:
                return pchain.consistent_validators(log=lambda m: None, attempts=len(gaps)), state
            except RuntimeError as e:
                return e, state

    def test_exact_match_returns_at_once(self):
        (_, summed, reported), state = self.run_with([0, 0, 0])
        self.assertEqual((summed, reported), (TOTAL, TOTAL))
        self.assertEqual(state["i"], 0)

    def test_retries_until_exact(self):
        (_, summed, reported), state = self.run_with([435 * AVAX, 0, 0])
        self.assertEqual(summed, reported)
        self.assertEqual(state["i"], 1)

    def test_small_gap_accepts_the_closest_read(self):
        # the gaps seen in the failed run of 2026-12-23
        (_, summed, reported), state = self.run_with([906_870_000_000, 435_500_000_000, 906_870_000_000])
        self.assertEqual(summed - reported, 435_500_000_000)
        self.assertEqual(state["i"], 2)

    def test_large_gap_stops_the_build_in_both_directions(self):
        for sign in (1, -1):
            out, _ = self.run_with([sign * TOTAL // 5000] * 3)   # 0.02%
            self.assertIsInstance(out, RuntimeError)

    def test_gap_is_logged_as_a_warning_and_does_not_fail(self):
        rep = Report("2026-12-22")
        rep.reconcile("stake_list", "", 227308773.0, 227308337.5, tol_pct=0.0, hard=False)
        rep.reconcile("stake_list_exact", "", 1.0, 1.0, tol_pct=0.0, hard=False)
        self.assertEqual([c["status"] for c in rep.checks], ["warn", "pass"])
        self.assertFalse(rep.failed())


if __name__ == "__main__":
    unittest.main()
