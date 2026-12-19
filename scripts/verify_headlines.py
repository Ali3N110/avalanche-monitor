#!/usr/bin/env python3
"""Recompute the headline KPIs by a second, independent code path and compare with data/kpis.json.

Shares no code with scripts/monitor: its own HTTP calls, date math, block search and unit conversion.
Where possible it also uses a different provider than the pipeline. Run after build_data.py.
"""
import json
import os
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C_RPC = "https://api.avax.network/ext/bc/C/rpc"
P_RPC = "https://api.avax.network/ext/bc/P"
BURN = "0x0100000000000000000000000000000000000000"
UA = {"User-Agent": "avalanche-monitor-verify", "Content-Type": "application/json"}


def get(url, body=None):
    for i in range(6):
        try:
            data = json.dumps(body).encode() if body is not None else None
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=UA), timeout=90) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            if i == 5:
                raise
            time.sleep(3 * (i + 1))
            last = e  # noqa: F841


def call(url, method, params):
    j = get(url, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in j:
        raise RuntimeError(j["error"])
    return j["result"]


def midnight(d):
    return int(datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp())


def block_ts(n):
    return int(call(C_RPC, "eth_getBlockByNumber", [hex(n), False])["timestamp"], 16)


def first_block_at(ts):
    """Plain bisection (the pipeline uses interpolation search)."""
    lo, hi = 1, int(call(C_RPC, "eth_blockNumber", []), 16)
    while lo < hi:
        mid = (lo + hi) // 2
        if block_ts(mid) >= ts:
            hi = mid
        else:
            lo = mid + 1
    return lo


def burn_at(block):
    return int(call(C_RPC, "eth_getBalance", [BURN, hex(block)]), 16)


def main():
    k = json.load(open(os.path.join(ROOT, "data", "kpis.json")))
    meta = json.load(open(os.path.join(ROOT, "data", "meta.json")))
    lcd = date.fromisoformat(meta["last_complete_day"])
    start30 = lcd - timedelta(days=29)
    rows = []

    def row(name, published, recomputed, how, tol):
        diff = None if not published or recomputed is None else abs(published - recomputed) / abs(published) * 100
        ok = diff is not None and diff <= tol
        rows.append((name, published, recomputed, diff, tol, "ok" if ok else "CHECK", how))

    # 1. Transactions, 30-day average: Routescan directly (pipeline uses Builder Hub)
    rs = get("https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api?module=stats&action=dailytx"
             f"&startdate={start30}&enddate={lcd}&sort=asc")["result"]
    rs_days = {r["UTCDate"][:10]: int(r["transactionCount"]) for r in rs}
    want = [str(start30 + timedelta(days=i)) for i in range(30)]
    tx_avg = sum(rs_days[d] for d in want) / 30 if all(d in rs_days for d in want) else None
    row("Transactions per day, 30d avg", k["tx_30d_avg"]["value"], tx_avg, "Routescan dailytx", 1.0)

    # 2. AVAX burned, last 30 days: two balance reads, bisection block search (pipeline sums 30 daily deltas)
    b0, b1 = first_block_at(midnight(start30)), first_block_at(midnight(lcd + timedelta(days=1)))
    burn30 = (burn_at(b1 - 1) - burn_at(b0 - 1)) / 10 ** 18
    row("AVAX burned, last 30 days", k["burn_30d"]["value"], burn30, "burn balance at 2 boundaries, bisection", 0.001)

    # 3. C-Chain burn all time through lcd
    row("C-Chain burn, all time", k["burn_all_time"]["c_chain"], burn_at(b1 - 1) / 10 ** 18, "burn balance at end of last day", 0.001)

    # 4. Stake and validators: live P-Chain (pipeline also reads live; this is a re-read minutes later)
    stake = int(call(P_RPC, "platform.getTotalStake", {"subnetID": "11111111111111111111111111111111LpoYY"})["weight"]) / 1e9
    vals = call(P_RPC, "platform.getCurrentValidators", {})["validators"]
    row("AVAX staked", k["stake"]["value"], stake, "platform.getTotalStake re-read", 0.5)
    row("Validators", k["validators"]["value"], len(vals), "getCurrentValidators re-read", 1.0)

    # 5. TVL and stablecoins: DefiLlama raw rows, own date handling
    tvl = {datetime.fromtimestamp(int(r["date"]), timezone.utc).date(): r["tvl"]
           for r in get("https://api.llama.fi/v2/historicalChainTvl/Avalanche")}
    row("DeFi TVL", k["tvl"]["value"], tvl.get(lcd), "DefiLlama historicalChainTvl", 0.5)
    st = {datetime.fromtimestamp(int(r["date"]), timezone.utc).date(): r["totalCirculatingUSD"].get("peggedUSD")
          for r in get("https://stablecoins.llama.fi/stablecoincharts/Avalanche")}
    row("Stablecoin supply", k["stables"]["value"], st.get(lcd), "DefiLlama stablecoincharts", 0.5)

    # 6. Price: Kraken daily close (pipeline uses Coinbase)
    since = midnight(lcd) - 86400
    ohlc = get(f"https://api.kraken.com/0/public/OHLC?pair=AVAXUSD&interval=1440&since={since}")["result"]
    series = next(v for kk, v in ohlc.items() if kk != "last")
    kr = {datetime.fromtimestamp(int(r[0]), timezone.utc).date(): float(r[4]) for r in series}
    row("AVAX price", k["price"]["value"], kr.get(lcd), "Kraken OHLC close", 2.0)

    print(f"Headline verification for {lcd} (UTC)\n")
    print(f"{'metric':34} {'published':>16} {'recomputed':>16} {'diff %':>8} {'tol %':>6}  status  method")
    for n, p, r, d, t, s, how in rows:
        fp = f"{p:,.2f}" if p is not None else "n/a"
        fr = f"{r:,.2f}" if r is not None else "n/a"
        fd = f"{d:.4f}" if d is not None else "n/a"
        print(f"{n:34} {fp:>16} {fr:>16} {fd:>8} {t:>6}  {s:6}  {how}")
    return 0 if all(r[5] == "ok" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
