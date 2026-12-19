"""Avalanche Data API (Glacier). Keyless works; AVAX_DATA_API_KEY (optional) raises rate limits."""
import json
import os

from ..net import env_key, http_json
from ..series import utc_day

G = "https://glacier-api.avax.network/v1/networks/mainnet"


def _headers():
    k = env_key("AVAX_DATA_API_KEY")
    return {"x-glacier-api-key": k} if k else None


def _pages(path, key, page_size=100, max_pages=200):
    out, tok = [], None
    for _ in range(max_pages):
        url = f"{G}/{path}?pageSize={page_size}" + (f"&pageToken={tok}" if tok else "")
        j = http_json(url, headers=_headers())
        out.extend(j.get(key, []))
        tok = j.get("nextPageToken")
        if not tok:
            return out
    raise RuntimeError(f"glacier {path}: more than {max_pages} pages")


def l1s(cache_path, log=print):
    """All subnets converted to L1 (ACP-77), with the UTC day of the conversion transaction (cached)."""
    subnets = _pages("subnets", "subnets")
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path) as f:
            cache = json.load(f)
    out = []
    for s in subnets:
        if not s.get("isL1"):
            continue
        h = s.get("l1ConversionTransactionHash")
        if h and h not in cache:
            tx = http_json(f"{G}/blockchains/p-chain/transactions/{h}", headers=_headers())
            cache[h] = utc_day(tx["blockTimestamp"])
        out.append({"subnetId": s["subnetId"], "converted": cache.get(h),
                    "chains": [b.get("blockchainName") or b.get("blockchainId") for b in s.get("blockchains", [])]})
    with open(cache_path + ".tmp", "w") as f:
        json.dump(cache, f, separators=(",", ":"), sort_keys=True)
    os.replace(cache_path + ".tmp", cache_path)
    return len(subnets), out


def l1_validators():
    """Current L1 validators. remainingBalance (nAVAX) > 0 means the validator is funded and active."""
    return _pages("l1Validators", "validators")
