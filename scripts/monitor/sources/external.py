"""Routescan (Snowtrace), DefiLlama, GeckoTerminal, price feeds, avalanchego upgrade schedule."""
import re
import time
from datetime import datetime, timezone

from ..net import http_json
from ..series import utc_day

RS = "https://api.routescan.io/v2/network/mainnet/evm/43114/etherscan/api"
LLAMA = "https://api.llama.fi"
STABLES = "https://stablecoins.llama.fi"


# ---- Routescan: independent daily tx count and fees --------------------------------------------
def routescan_daily(action, field, start, end):
    j = http_json(f"{RS}?module=stats&action={action}&startdate={start}&enddate={end}&sort=asc")
    if j.get("status") != "1":
        raise RuntimeError(f"routescan {action}: {j.get('result')}")
    return {r["UTCDate"]: float(r[field]) for r in j["result"]}


# ---- DefiLlama ----------------------------------------------------------------------------------
def llama_tvl():
    return {utc_day(r["date"]): float(r["tvl"]) for r in http_json(f"{LLAMA}/v2/historicalChainTvl/Avalanche")}


def llama_chain_tvl_now():
    for c in http_json(f"{LLAMA}/v2/chains"):
        if c.get("name") == "Avalanche":
            return float(c["tvl"])
    raise RuntimeError("Avalanche missing from /v2/chains")


def llama_dex_avalanche():
    j = http_json(f"{LLAMA}/overview/dexs/Avalanche?excludeTotalDataChartBreakdown=false", timeout=120)
    total = {utc_day(t): float(v) for t, v in j["totalDataChart"]}
    by_proto = {}
    for t, row in j.get("totalDataChartBreakdown", []):
        by_proto[utc_day(t)] = {k: float(v) for k, v in row.items()}
    return total, by_proto


def llama_dex_all_chains():
    j = http_json(f"{LLAMA}/overview/dexs?excludeTotalDataChartBreakdown=true", timeout=120)
    return {utc_day(t): float(v) for t, v in j["totalDataChart"]}


def llama_stable_total():
    rows = http_json(f"{STABLES}/stablecoincharts/Avalanche", timeout=120)
    return {utc_day(r["date"]): float(r["totalCirculatingUSD"].get("peggedUSD", 0.0))
            for r in rows if r.get("totalCirculatingUSD")}


def llama_stables_snapshot():
    """Current circulating supply on Avalanche per stablecoin (USD-pegged only)."""
    j = http_json(f"{STABLES}/stablecoins?includePrices=true", timeout=120)
    out = []
    for a in j["peggedAssets"]:
        cc = a.get("chainCirculating", {}).get("Avalanche")
        if not cc or a.get("pegType") != "peggedUSD":
            continue
        v = float(cc.get("current", {}).get("peggedUSD", 0.0))
        if v > 0:
            out.append({"symbol": a["symbol"], "name": a["name"], "backing": a.get("pegMechanism"), "usd": v})
    return sorted(out, key=lambda r: -r["usd"])


def llama_top_protocols(n=15):
    rows = []
    for p in http_json(f"{LLAMA}/protocols", timeout=120):
        v = (p.get("chainTvls") or {}).get("Avalanche")
        if isinstance(v, (int, float)) and v > 0 and p.get("category") != "CEX":
            rows.append({"name": p["name"], "category": p.get("category"), "tvl": float(v)})
    return sorted(rows, key=lambda r: -r["tvl"])[:n]


# ---- GeckoTerminal ------------------------------------------------------------------------------
def top_pools(n=10):
    j = http_json("https://api.geckoterminal.com/api/v2/networks/avax/pools?page=1&sort=h24_volume_usd_desc")
    out = []
    for p in j["data"][:n]:
        a = p["attributes"]
        dex = (p.get("relationships", {}).get("dex", {}).get("data") or {}).get("id")
        out.append({"pool": a["name"], "dex": dex, "volume_24h": float(a["volume_usd"]["h24"]),
                    "liquidity": float(a.get("reserve_in_usd") or 0.0)})
    return out


# ---- Prices (USD per AVAX, UTC daily close) ------------------------------------------------------
def coinbase_daily_close(start="2021-10-01"):
    """Coinbase Exchange daily candles. Candle for day D covers D 00:00 to 24:00 UTC; we keep its close."""
    out = {}
    t0 = int(datetime.fromisoformat(start).replace(tzinfo=timezone.utc).timestamp())
    now = int(time.time())
    while t0 < now:
        t1 = min(t0 + 299 * 86400, now)
        a = datetime.fromtimestamp(t0, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        b = datetime.fromtimestamp(t1, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = http_json(f"https://api.exchange.coinbase.com/products/AVAX-USD/candles?granularity=86400&start={a}&end={b}")
        for ts, low, high, opn, close, vol in rows:
            out[utc_day(ts)] = float(close)
        t0 = t1
    return out


def coingecko_daily_close():
    """CoinGecko free API, 365 days. A point stamped D 00:00 UTC is the price at the start of D,
    which is the close of D-1, so it is shifted back one day."""
    j = http_json("https://api.coingecko.com/api/v3/coins/avalanche-2/market_chart?vs_currency=usd&days=365&interval=daily")
    out = {}
    for ts, p in j["prices"]:
        ts = ts / 1000
        if ts % 86400 == 0:
            out[utc_day(ts - 86400)] = float(p)
    return out


def kraken_daily_close():
    j = http_json("https://api.kraken.com/0/public/OHLC?pair=AVAXUSD&interval=1440")
    if j.get("error"):
        raise RuntimeError(f"kraken: {j['error']}")
    rows = next(v for k, v in j["result"].items() if k != "last")
    return {utc_day(r[0]): float(r[4]) for r in rows}


# ---- Network upgrades ----------------------------------------------------------------------------
UPGRADE_GO = "https://raw.githubusercontent.com/ava-labs/avalanchego/master/upgrade/upgrade.go"
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}


def parse_upgrades(go_src):
    """Mainnet activation times from avalanchego's upgrade.go. Skips unscheduled and Pre/Post sub-phases."""
    block = re.split(r"\n\s*}\s*\n", go_src.split("Mainnet = Config{", 1)[1], maxsplit=1)[0]
    out = []
    pat = re.compile(r"(\w+)Time:\s*time\.Date\((\d{4}),\s*time\.(\w+),\s*(\d+),\s*(\d+),\s*(\d+)")
    for name, y, mon, d, h, mi in pat.findall(block):
        if "Pre" in name or "Post" in name:
            continue
        dt = datetime(int(y), MONTHS[mon], int(d), int(h), int(mi), tzinfo=timezone.utc)
        label = re.sub(r"ApricotPhase(\d)", r"Apricot Phase \1", name)
        out.append({"name": label, "time": dt.isoformat().replace("+00:00", "Z"), "date": dt.date().isoformat()})
    return out


def upgrades():
    import urllib.request
    from ..net import UA
    req = urllib.request.Request(UPGRADE_GO, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return parse_upgrades(r.read().decode())
