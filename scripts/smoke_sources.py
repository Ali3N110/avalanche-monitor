#!/usr/bin/env python3
"""Quick smoke test of every external source function (prints shapes, not used by the pipeline)."""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from monitor.sources import external as X  # noqa: E402
from monitor.sources import pchain, glacier  # noqa: E402


def show(name, f):
    t = time.time()
    try:
        r = f()
        if isinstance(r, dict) and r and all(isinstance(k, str) and k[:2] == "20" for k in list(r)[:3]):
            ks = sorted(r)
            s = f"{len(r)} days {ks[0]}..{ks[-1]} last={r[ks[-1]] if not isinstance(r[ks[-1]], dict) else dict(list(r[ks[-1]].items())[:4])}"
        elif isinstance(r, tuple):
            s = " | ".join(str(x)[:200] for x in r)
        else:
            s = str(r)[:500]
        print(f"OK  {name} ({time.time() - t:.1f}s): {s}")
    except Exception as e:  # noqa: BLE001
        print(f"ERR {name}: {e}")


show("routescan dailytx", lambda: X.routescan_daily("dailytx", "transactionCount", "2026-12-01", "2026-12-18"))
show("routescan dailytxnfee", lambda: X.routescan_daily("dailytxnfee", "transactionFee_Eth", "2026-12-01", "2026-12-18"))
show("llama tvl", X.llama_tvl)
show("llama tvl now", X.llama_chain_tvl_now)
show("llama dex", lambda: (lambda t, b: (f"{len(t)} days last {max(t)}={t[max(t)]}", f"breakdown days {len(b)} last protos {len(b[max(b)]) if b else 0}: {sorted(b[max(b)].items(), key=lambda x: -x[1])[:4] if b else ''}"))(*X.llama_dex_avalanche()))
show("llama dex all", X.llama_dex_all_chains)
show("llama stable total", X.llama_stable_total)
show("llama stables snapshot", lambda: X.llama_stables_snapshot()[:6])
show("llama protocols", lambda: X.llama_top_protocols(6))
show("gecko pools", lambda: X.top_pools(3))
show("coinbase", lambda: X.coinbase_daily_close("2026-11-01"))
show("coingecko", X.coingecko_daily_close)
show("kraken", X.kraken_daily_close)
show("upgrades", X.upgrades)
show("pchain", lambda: pchain.snapshot(time.time()))
