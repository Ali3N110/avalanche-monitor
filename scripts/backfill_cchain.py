#!/usr/bin/env python3
"""Resolve and cache C-Chain UTC day boundaries (block number + burn address balance).

The daily pipeline calls the same function and only resolves the few new days. Run this once to build
the full history, or with --from/--to to (re)check a range. Usage:
  python scripts/backfill_cchain.py [--from 2020-09-23] [--to YYYY-MM-DD] [--workers 8]
"""
import argparse
import os
import sys
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitor.sources.cchain import update_boundaries  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "data", "cache", "c_day_boundaries.json")

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="a", default="2020-09-23")
    ap.add_argument("--to", dest="b", default=datetime.now(timezone.utc).date().isoformat())
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    t = time.time()
    cache = update_boundaries(CACHE, a.a, a.b, workers=a.workers)
    print(f"ok: {len(cache)} boundaries cached in {time.time() - t:.0f}s")
