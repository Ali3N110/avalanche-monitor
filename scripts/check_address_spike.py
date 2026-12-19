"""Check an active-address spike independently of Builder Hub.

Samples K evenly spaced C-Chain blocks of each UTC day (day boundaries from
data/cache/c_day_boundaries.json) over the public RPC and scales per-block counts
of transaction senders, recipients and ERC-20 Transfer recipients to the day.
"Seen once in sample" near 100% means the recipients are fresh, one-off addresses.

Usage: python scripts/check_address_spike.py data/cache/c_day_boundaries.json 200 2026-04-23 2026-04-25
"""
import datetime, json, sys, urllib.request, collections, concurrent.futures as cf, time

RPC = "https://api.avax.network/ext/bc/C/rpc"
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"

def call(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    for i in range(6):
        try:
            req = urllib.request.Request(RPC, body, {"Content-Type": "application/json", "User-Agent": "avalanche-monitor-check"})
            r = json.load(urllib.request.urlopen(req, timeout=60))
            if "error" in r: raise RuntimeError(r["error"])
            return r["result"]
        except Exception as e:
            time.sleep(5 * (i + 1)); last = e
    raise last

def block(n):
    b = call("eth_getBlockByNumber", [hex(n), True])
    logs = call("eth_getLogs", [{"fromBlock": hex(n), "toBlock": hex(n), "topics": [TRANSFER]}])
    return b, [{"logs": logs}]

def sample(first, last, k):
    step = (last - first) // k
    nums = [first + i * step for i in range(k)]
    tx_from, tx_to, log_to = collections.Counter(), collections.Counter(), collections.Counter()
    by_contract = collections.Counter()
    ntx = 0
    with cf.ThreadPoolExecutor(2) as ex:
        for b, rc in ex.map(block, nums):
            for t in b["transactions"]:
                ntx += 1
                tx_from[t["from"].lower()] += 1
                if t.get("to"): tx_to[t["to"].lower()] += 1
            for r in rc:
                for lg in r["logs"]:
                    if lg["topics"] and lg["topics"][0] == TRANSFER and len(lg["topics"]) >= 3:
                        a = "0x" + lg["topics"][2][-40:]
                        log_to[a] += 1
                        by_contract[lg["address"].lower()] += 1
    return dict(k=k, ntx=ntx, tx_from=tx_from, tx_to=tx_to, log_to=log_to, by_contract=by_contract)

if __name__ == "__main__":
    bounds = json.load(open(sys.argv[1]))
    for day in sys.argv[3:]:
        nxt = (datetime.date.fromisoformat(day) + datetime.timedelta(days=1)).isoformat()
        a, b = bounds[day][0], bounds[nxt][0] - 1
        blocks = b - a + 1
        s = sample(a, b, int(sys.argv[2]))
        k = s["k"]
        f = lambda c: sum(c.values()) / k * blocks
        u = lambda c: len(c) / k * blocks
        once = sum(1 for v in s["log_to"].values() if v == 1)
        print(f"{day} blocks={blocks} sample={k} txs/day~{s['ntx']/k*blocks:,.0f}")
        print(f"  tx senders occ/day~{f(s['tx_from']):,.0f}  tx recipients occ/day~{f(s['tx_to']):,.0f}")
        print(f"  ERC20 Transfer recipients occ/day~{f(s['log_to']):,.0f}  unique-in-sample scaled~{u(s['log_to']):,.0f}  seen once in sample={once/len(s['log_to']):.0%}")
        for c, n in s["by_contract"].most_common(4):
            print(f"    token {c}: {n/k*blocks:,.0f} transfers/day")
