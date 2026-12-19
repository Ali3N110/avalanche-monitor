"""C-Chain public RPC (archive): UTC day-boundary blocks and the burn address balance.

On the C-Chain every transaction fee is sent to the BlackholeAddr 0x0100...0000, which no key controls,
so its balance is the cumulative AVAX burned on the C-Chain (fees plus anything sent there directly).

For every UTC day D we store:
  block(D) = first block whose timestamp >= D 00:00:00 UTC
  burn(D)  = burn address balance (wei) at block(D) - 1, i.e. at the end of day D-1
Then for day D: blocks produced = block(D+1) - block(D); AVAX burned = burn(D+1) - burn(D).
"""
import json
import os
from concurrent.futures import ThreadPoolExecutor

from ..net import FetchError, http_json, rpc
from ..series import add_days, day_range, day_start_ts
from ..units import hex_to_int

C_RPC = "https://api.avax.network/ext/bc/C/rpc"
BURN_ADDR = "0x0100000000000000000000000000000000000000"


class CChain:
    def __init__(self, url=C_RPC):
        self.url = url
        self._ts = {}

    def head(self):
        return hex_to_int(rpc(self.url, "eth_blockNumber", []))

    def ts(self, n):
        if n not in self._ts:
            b = rpc(self.url, "eth_getBlockByNumber", [hex(n), False])
            self._ts[n] = hex_to_int(b["timestamp"])
        return self._ts[n]

    def first_block_at_or_after(self, target, lo, hi):
        """Smallest block n in (lo, hi] with ts(n) >= target, given ts(lo) < target <= ts(hi).
        Alternates interpolation and bisection steps, so it is fast on even block spacing and safe on idle gaps."""
        assert self.ts(lo) < target <= self.ts(hi), (lo, hi, target)
        step = 0
        while hi - lo > 1:
            tl, th = self.ts(lo), self.ts(hi)
            if step % 2 == 0 and th > tl:
                guess = lo + int((target - tl) * (hi - lo) / (th - tl))
                mid = min(max(guess, lo + 1), hi - 1)
            else:
                mid = (lo + hi) // 2
            if self.ts(mid) >= target:
                hi = mid
            else:
                lo = mid
            step += 1
        return hi

    def balance(self, block, addr=BURN_ADDR):
        return hex_to_int(rpc(self.url, "eth_getBalance", [addr, hex(block)]))


RS_BLOCK = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api?module=block&action=getblocknobytime&closest=after&timestamp="


def routescan_hint(ts):
    """Routescan's block for a timestamp. Used only as a guess; the caller verifies it on the RPC."""
    try:
        j = http_json(RS_BLOCK + str(ts), tries=2, timeout=20)
        return int(j["result"]) if j.get("status") == "1" else None
    except Exception:  # noqa: BLE001 - a missing hint just means a full search
        return None


def update_boundaries(cache_path, first_day, last_needed_day, workers=3, log=print):
    """Ensure the cache holds boundaries for every day in [first_day, last_needed_day]. Idempotent."""
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path) as f:
            cache = json.load(f)
    need = [d for d in day_range(first_day, last_needed_day) if d not in cache]
    if not need:
        return cache
    c = CChain()
    head = c.head()
    if c.ts(head) < day_start_ts(last_needed_day):
        raise RuntimeError(f"C-Chain head is before {last_needed_day} 00:00 UTC")
    known = sorted((d, v[0]) for d, v in cache.items())
    log(f"c-chain: resolving {len(need)} day boundaries")

    def bracket(d):
        t = day_start_ts(d)
        lo, hi = 0, head
        for kd, kb in known:  # tighten with cached neighbours
            if kd < d:
                lo = max(lo, kb - 1)
            elif kd > d:
                hi = min(hi, kb)
                break
        if c.ts(lo) >= t:
            lo = 0
        return t, lo, hi

    def resolve(d):
        try:
            return _resolve(d)
        except Exception as e:  # noqa: BLE001 - one failed day must not lose the others; next run retries it
            log(f"  {d}: {type(e).__name__}: {str(e)[:120]}")
            return d, None

    def _resolve(d):
        cc = CChain()
        cc._ts = c._ts  # shared cache of block timestamps (dict ops are thread-safe in CPython)
        t, lo, hi = bracket(d)
        b = None
        h = routescan_hint(t)
        # The hint is only accepted if the RPC confirms it: ts(h-1) < t <= ts(h). Otherwise search.
        if h and h > 1 and cc.ts(h - 1) < t <= cc.ts(h):
            b = h
        if b is None:
            b = cc.first_block_at_or_after(t, lo, hi)
        try:
            bal = str(cc.balance(b - 1))
        except FetchError as e:
            # The public node keeps no state for the first blocks of the chain (before ~block 1000,
            # Dec 2020). Store null: those days get no RPC burn value, everything later is unaffected.
            # Same for a short range around block 8,674,855 (2021-12-24) where the node reports
            # "incorrect state root on reconstruction".
            if "no state found" not in str(e) and "incorrect state root" not in str(e):
                raise
            bal = None
        return d, [b, bal]

    def save():
        tmp = cache_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(dict(sorted(cache.items())), f, separators=(",", ":"))
        os.replace(tmp, cache_path)

    # Coarse pass on month starts first so the fine pass gets tight brackets.
    coarse = [d for d in need if d.endswith("-01")]
    for group in (coarse, [d for d in need if d not in set(coarse)]):
        with ThreadPoolExecutor(max_workers=workers) as ex:
            for i, (d, v) in enumerate(ex.map(resolve, group)):
                if v is None:
                    continue
                cache[d] = v
                if i and i % 100 == 0:
                    save()
                    log(f"  {i}/{len(group)}")
        known = sorted((d, v[0]) for d, v in cache.items())
        save()
    left = [d for d in day_range(first_day, last_needed_day) if d not in cache]
    if left:
        log(f"c-chain: {len(left)} day boundaries still unresolved (first {left[:3]}); rerun to retry")
    return cache


def daily_from_boundaries(cache, days):
    """Per-day blocks and burn (wei int) for each day D whose D and D+1 boundaries are cached."""
    blocks, burn_wei = {}, {}
    for d in days:
        n = add_days(d, 1)
        if d in cache and n in cache:
            blocks[d] = cache[n][0] - cache[d][0]
            if cache[n][1] is not None and cache[d][1] is not None:
                burn_wei[d] = int(cache[n][1]) - int(cache[d][1])
    return blocks, burn_wei


def total_supply(token, url=C_RPC):
    return hex_to_int(rpc(url, "eth_call", [{"to": token, "data": "0x18160ddd"}, "latest"]))


def balance_of(token, holder, url=C_RPC):
    data = "0x70a08231" + holder.lower().replace("0x", "").rjust(64, "0")
    return hex_to_int(rpc(url, "eth_call", [{"to": token, "data": data}, "latest"]))
