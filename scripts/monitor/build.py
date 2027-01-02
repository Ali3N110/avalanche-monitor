"""Fetch every source, derive the published series, validate, then atomically publish to /data.

Nothing in /data changes unless every hard check passes. data/health.json is always written so the page
can say when the last refresh failed and which data it is still showing.
"""
import csv
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone

from . import series as S
from .net import env_key
from .sources import cchain, external as X, glacier, hub, pchain
from .units import navax_to_avax, wei_to_avax
from .validate import Report

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(ROOT, "data")
CACHE = os.path.join(DATA, "cache")
STAKE_LIVE_FAIL_PCT = 15.0   # largest real one-day move in the year to 2026-12-27 was 12.7%
VALIDATORS_LIVE_FAIL_PCT = 10.0   # same year: 6.2%
C_START = "2020-09-23"  # first C-Chain day in Builder Hub and Routescan


def log(*a):
    print(*a, flush=True)


def _r(x, n=6):
    return None if x is None else round(x, n)


def build(now=None):
    now = now or datetime.now(timezone.utc)
    lcd = S.last_complete_day(now)            # last complete UTC day: everything is cut here
    today = S.add_days(lcd, 1)
    days = S.day_range(C_START, lcd)
    rep = Report(lcd)
    out = {}

    # ---------------------------------------------------------------- C-Chain activity (Builder Hub)
    log("hub: chain-stats, primary-network-stats, gas-history, overview")
    cs = hub.chain_stats(43114, "all")
    pn = hub.primary_network_stats()
    gas = hub.gas_history(365)
    ov = hub.overview_stats("30d")
    H = lambda k: S.cut(hub.to_map(cs[k]), lcd)  # noqa: E731

    tx_hub = H("txCount")
    log("routescan: daily tx and fees")
    tx_rs = S.cut(X.routescan_daily("dailytx", "transactionCount", C_START, lcd), lcd)
    fee_rs = S.cut(X.routescan_daily("dailytxnfee", "transactionFee_Eth", C_START, lcd), lcd)
    tx, tx_filled, tx_missing = S.fill_gaps(tx_hub, tx_rs)
    # Days with no block at all (early 2020) have no row in either source. The RPC day boundaries
    # prove zero blocks, hence zero transactions; anything else stays missing and fails the check.
    log("c-chain rpc: day boundaries")
    bounds = cchain.update_boundaries(os.path.join(CACHE, "c_day_boundaries.json"), C_START, today, log=log)
    blocks, burn_wei = cchain.daily_from_boundaries(bounds, days)
    tx_zero_block_days = [d for d in tx_missing if blocks.get(d) == 0]
    for d in tx_zero_block_days:
        tx[d] = 0.0
    tx_missing = [d for d in tx_missing if d not in tx_zero_block_days]
    rep.require("tx_no_gaps", "C-Chain daily transactions have no missing days after gap fill",
                not tx_missing and max(tx) == lcd, f"missing={tx_missing[:5]} last={max(tx)} filled_from_routescan={len(tx_filled)}")
    hub_gap_days = set(S.gaps(tx_hub))

    act = S.cut(hub.to_map(cs["activeAddresses"]["daily"]), lcd)
    senders = H("activeSenders")
    new_addr = S.diff_cumulative(H("cumulativeAddresses"))
    contracts, deployers = H("contracts"), H("deployers")
    cum_contracts, cum_deployers = H("cumulativeContracts"), H("cumulativeDeployers")
    gas_used, gas_price = H("gasUsed"), H("avgGasPrice")
    fees_hub = H("feesPaid")
    for name, s in [("active_addresses", act), ("active_senders", senders), ("gas_used", gas_used), ("fees_hub", fees_hub)]:
        extra = set(S.gaps(s)) - hub_gap_days
        rep.require(f"{name}_gaps", f"{name}: no gaps beyond the known 2020-2021 Builder Hub gap days",
                    not extra and max(s) == lcd, f"unexpected gaps={sorted(extra)[:5]} last={max(s)}")

    # ---------------------------------------------------------------- C-Chain burn and blocks (RPC)
    burn_c = {d: wei_to_avax(w) for d, w in burn_wei.items()}
    burn_c_cum = {d: wei_to_avax(int(bounds[S.add_days(d, 1)][1])) for d in burn_c}  # through end of d
    rep.require("burn_rpc_recent", "C-Chain burn (RPC) present for every day of the last 365",
                all(d in burn_c for d in S.day_range(S.add_days(lcd, -364), lcd)), "")
    rep.sanity_nonneg("burn_rpc", burn_c)
    rep.sanity_nonneg("blocks", blocks)

    # ---------------------------------------------------------------- Prices
    log("prices: coinbase, coingecko, kraken")
    px = S.cut(X.coinbase_daily_close(), lcd)
    px_cg = S.cut(X.coingecko_daily_close(), lcd)
    px_kr = S.cut(X.kraken_daily_close(), lcd)
    rep.compare_series("price_cg", "AVAX daily close: Coinbase vs CoinGecko (last 90 days)", px, px_cg,
                       S.day_range(S.add_days(lcd, -89), lcd), tol_pct=2.0)
    rep.compare_series("price_kraken", "AVAX daily close: Coinbase vs Kraken (last 90 days)", px, px_kr,
                       S.day_range(S.add_days(lcd, -89), lcd), tol_pct=2.0)

    # ---------------------------------------------------------------- Cross-checks C-Chain
    last30 = S.day_range(S.add_days(lcd, -29), lcd)
    rep.compare_series("tx_routescan", "Daily transactions: Builder Hub vs Routescan (last 30 days)",
                       tx_hub, tx_rs, last30, tol_pct=1.0)
    rep.compare_series("burn_hub", "Daily C-Chain fees: burn address delta (RPC) vs Builder Hub feesPaid (last 30 days)",
                       burn_c, fees_hub, last30, tol_pct=1.0)
    rep.compare_series("burn_routescan", "Daily C-Chain fees: burn address delta (RPC) vs Routescan (last 30 days)",
                       burn_c, fee_rs, last30, tol_pct=1.0)
    rep.compare_series("tx_routescan_all", "Daily transactions: Builder Hub vs Routescan (full history, info)",
                       tx_hub, tx_rs, sorted(set(tx_hub) & set(tx_rs)), tol_pct=1.0, hard=False)
    rep.compare_series("burn_hub_all", "Daily C-Chain fees: RPC vs Builder Hub (full history, info)",
                       burn_c, fees_hub, sorted(set(burn_c) & set(fees_hub)), tol_pct=1.0, hard=False)
    cum_tx = H("cumulativeTxCount")
    yr = S.day_range(S.add_days(lcd, -364), lcd)
    rep.reconcile("tx_cumulative", "Sum of daily transactions (last 365 days) vs change in Builder Hub cumulativeTxCount",
                  sum(tx[d] for d in yr), cum_tx[lcd] - cum_tx[S.add_days(yr[0], -1)], tol_pct=0.1)
    rep.reconcile("blocks_head", "Blocks counted from day boundaries vs block height difference",
                  sum(blocks[d] for d in days if d in blocks), bounds[today][0] - bounds[C_START][0], tol_pct=0.0)

    tps = {d: tx[d] / 86400.0 for d in tx}
    interval = {d: 86400.0 / blocks[d] for d in blocks if blocks[d] > 0}
    fee_per_tx = {d: burn_c[d] / tx[d] for d in burn_c if tx.get(d)}
    fees_usd = {d: burn_c[d] * px[d] for d in burn_c if d in px}
    for k, s in [("tx", tx), ("active_addresses", act), ("burn_c", burn_c), ("gas_used", gas_used)]:
        rep.flag_jumps(k, s)

    out["cchain"] = S.to_columns({
        "tx": tx, "tps": tps, "active_addresses": act, "active_senders": senders, "new_addresses": new_addr,
        "contracts": contracts, "deployers": deployers, "cum_contracts": cum_contracts, "cum_deployers": cum_deployers,
        "gas_used": gas_used, "gas_price_mean_navax": gas_price, "blocks": blocks, "block_interval_s": interval,
    }, days)
    out["cchain"]["tx_filled_days"] = tx_filled
    out["cchain"]["tx_zero_block_days"] = tx_zero_block_days
    out["cchain"]["burn_rpc_missing_days"] = [d for d in days if d in blocks and d not in burn_c]
    out["cchain"]["gas_recent"] = [{"date": r["d"], "p50": r.get("p50"), "p95": r.get("p95"),
                                    "floor": (r.get("floor") or {}).get("floor")}
                                   for r in sorted(gas["daily"], key=lambda r: r["d"]) if r["d"] <= lcd]

    # ---------------------------------------------------------------- Burn by chain (Builder Hub, lags)
    pf, xf, vf = H("pChainFeesDaily"), H("xChainFeesDaily"), H("validatorFeesDaily")
    hub_burn_last = min(max(pf), max(xf), max(vf))
    bdays = S.day_range(C_START, lcd)
    rewards = S.cut(hub.to_map(pn["daily_rewards"]), lcd)
    net = {}
    for d in bdays:
        if d <= hub_burn_last and d in burn_c and d in rewards and d in pf:
            net[d] = rewards[d] - (burn_c[d] + pf[d] + xf.get(d, 0) + vf.get(d, 0))
    cum_c_now = wei_to_avax(int(bounds[today][1]))
    cum_px = {k: H(k)[hub_burn_last] for k in ("cumulativePChainFees", "cumulativeXChainFees", "cumulativeValidatorFees")}
    rep.reconcile("hub_cum_cchain", "C-Chain cumulative burn at Builder Hub's last burn day: RPC balance vs Hub cumulativeCChainFees (info)",
                  burn_c_cum.get(hub_burn_last), H("cumulativeCChainFees").get(hub_burn_last), tol_pct=1.0, hard=False)
    out["burn"] = S.to_columns({"c_chain": burn_c, "c_chain_usd": fees_usd, "c_chain_cum": burn_c_cum,
                                "fee_per_tx": fee_per_tx, "tx": {d: tx[d] for d in burn_c if d in tx}, "p_chain": pf, "x_chain": xf, "l1_validator_fees": vf,
                                "rewards": rewards, "net_emissions": net}, bdays)
    out["burn"]["hub_burn_last"] = hub_burn_last
    out["burn"]["all_time"] = {"c_chain": cum_c_now, "c_chain_through": lcd,
                               "p_chain": cum_px["cumulativePChainFees"], "x_chain": cum_px["cumulativeXChainFees"],
                               "l1_validator_fees": cum_px["cumulativeValidatorFees"], "others_through": hub_burn_last}

    # ---------------------------------------------------------------- Staking
    log("p-chain rpc: validator snapshot")
    snap = pchain.snapshot(now.timestamp(), log=log)
    P = lambda k: S.cut(hub.to_map(pn[k]), lcd)  # noqa: E731
    vcount, dcount = P("validator_count"), P("delegator_count")
    vstake = {d: navax_to_avax(v) for d, v in P("validator_weight").items()}
    dstake = {d: navax_to_avax(v) for d, v in P("delegator_weight").items()}
    sdays = S.day_range(min(vcount), lcd)
    out["staking"] = S.to_columns({"validators": vcount, "delegations": dcount, "validator_stake": vstake,
                                   "delegated_stake": dstake,
                                   "total_stake": {d: vstake[d] + dstake[d] for d in vstake if d in dstake}}, sdays)
    hub_total = vstake[lcd] + dstake[lcd]
    # Exact match expected. A gap up to pchain.STAKE_TOL_PCT is a warning; a larger one already stopped the build.
    rep.reconcile("stake_list", "Total stake: sum of the P-Chain validator list vs getTotalStake (warns on any gap, build stops above 0.01%)",
                  snap["total_stake"], snap["total_stake_reported"], tol_pct=0.0, hard=False)
    # Builder Hub is an end-of-day value and the P-Chain read is live, up to a day later. Stake really moves
    # more than 1% on many days, so this comparison warns above 1% and only fails on a gross error.
    rep.reconcile("stake_total", "Total stake: Builder Hub (end of last day) vs P-Chain validator list (live; warns above 1%, fails above 15%)",
                  hub_total, snap["total_stake"], tol_pct=1.0, fail_pct=STAKE_LIVE_FAIL_PCT)
    rep.reconcile("stake_delegated", "Delegated stake: Builder Hub (end of last day) vs P-Chain (live; warns above 1%, fails above 15%)",
                  dstake[lcd], snap["delegated_stake"], tol_pct=1.0, fail_pct=STAKE_LIVE_FAIL_PCT)
    # Earlier live reads vs the Builder Hub day ends around them. One read outside is a warning, because stake
    # can leave and return within a day (2027-01-01: 2.6% below both day ends at 13:06, restaked by midnight).
    # Three in a row is a source error and fails.
    reads = _record_stake_read(now, snap)
    htotal = {d: vstake[d] + dstake[d] for d in vstake if d in dstake}
    for cid, label, key, hs, tol, top_pct in (
            ("stake_total_range", "Total stake", "total_stake", htotal, 1.0, STAKE_LIVE_FAIL_PCT),
            ("stake_delegated_range", "Delegated stake", "delegated_stake", dstake, 1.0, STAKE_LIVE_FAIL_PCT),
            ("validators_range", "Validator count", "validators", vcount, 2.0, VALIDATORS_LIVE_FAIL_PCT)):
        rep.between(cid, f"{label}: earlier P-Chain live reads vs the Builder Hub day ends around them "
                         f"(one outside warns, three in a row or above {top_pct:g}% fails)",
                    checkable_reads(reads, key, hs, lcd), tol_pct=tol, fail_pct=top_pct)
    rep.reconcile("validators", "Validator count: Builder Hub (end of last day) vs P-Chain (live; warns above 2%, fails above 10%)",
                  vcount[lcd], snap["validators"], tol_pct=2.0, fail_pct=VALIDATORS_LIVE_FAIL_PCT)
    rep.reconcile("delegations", "Delegation count: Builder Hub vs P-Chain (live; count falls fast, timing-sensitive)",
                  dcount[lcd], snap["delegations"], tol_pct=5.0, hard=False)
    snap_rows = _append_snapshot(now, snap)
    out["staking"]["snapshot"] = snap
    out["staking"]["snapshot_history"] = snap_rows

    # ---------------------------------------------------------------- L1s
    log("glacier: subnets, L1 validators")
    n_subnets, l1list = glacier.l1s(os.path.join(CACHE, "l1_conversions.json"), log=log)
    l1v = glacier.l1_validators()
    funded = [v for v in l1v if int(v.get("remainingBalance", 0)) > 0]
    conv = {}
    for r in l1list:
        if r["converted"] and r["converted"] <= lcd:
            conv[r["converted"]] = conv.get(r["converted"], 0) + 1
    ldays = S.day_range(min(conv), lcd) if conv else []
    conv_full = {d: conv.get(d, 0) for d in ldays}
    top = [c for c in ov["chains"] if str(c.get("chainId")) != "43114" and c.get("metricsOk")]
    top = sorted(top, key=lambda c: -(c.get("txCount") or 0))[:12]
    out["l1"] = {
        **S.to_columns({"conversions": conv_full, "l1s_cumulative": S.cumulative(conv_full)}, ldays),
        "subnets_total": n_subnets, "l1s_total": len(l1list),
        "l1_validators": len(l1v), "l1_validators_funded": len(funded),
        "l1s_with_funded_validator": len({v["subnetId"] for v in funded}),
        "l1_validator_balance_avax": navax_to_avax(sum(int(v.get("remainingBalance", 0)) for v in funded)),
        "top_chains": [{"name": c["chainName"], "chain_id": str(c["chainId"]), "tx": c.get("txCount"),
                        "active_addresses": c.get("activeAddresses"), "validators": c.get("validatorCount")} for c in top],
        "top_chains_coverage": ov.get("coverage"),
        "fees_daily": S.to_columns({"l1_validator_fees": vf}, S.day_range(min(vf), lcd)),
        "fees_last": max(vf),
    }
    rep.reconcile("l1_conversion_dates", "Every L1 has a conversion date", len(l1list),
                  sum(1 for r in l1list if r["converted"]), tol_pct=0.0)

    # ---------------------------------------------------------------- DeFi
    log("defillama, geckoterminal")
    tvl = S.cut(X.llama_tvl(), lcd)
    rep.reconcile("tvl_now", "TVL: DefiLlama last complete day vs DefiLlama live (same provider, consistency, info)",
                  tvl[lcd], X.llama_chain_tvl_now(), tol_pct=10.0, hard=False)
    dex, dex_by = X.llama_dex_avalanche()
    dex, dex_by = S.cut(dex, lcd), S.cut(dex_by, lcd)
    dex_all = S.cut(X.llama_dex_all_chains(), lcd)
    share = {d: dex[d] / dex_all[d] * 100.0 for d in dex if dex_all.get(d)}
    recent = S.day_range(S.add_days(lcd, -89), lcd)
    totals = {}
    for d in recent:
        for p, v in dex_by.get(d, {}).items():
            totals[p] = totals.get(p, 0.0) + v
    top_dex = [p for p, _ in sorted(totals.items(), key=lambda x: -x[1])[:8]]
    ddays = S.day_range(min(dex), lcd)
    by_cols = {p: {d: dex_by.get(d, {}).get(p, 0.0) for d in ddays} for p in top_dex}
    by_cols["Other"] = {d: sum(v for p, v in dex_by.get(d, {}).items() if p not in top_dex) for d in ddays}
    rep.reconcile("dex_breakdown", "DEX volume: sum of protocol breakdown vs total (last day)",
                  sum(dex_by.get(lcd, {}).values()), dex[lcd], tol_pct=1.0, hard=False)
    stab = S.cut(X.llama_stable_total(), lcd)
    stab_now = X.llama_stables_snapshot()
    rep.reconcile("stables_snapshot", "Stablecoins: sum of per-asset supply vs DefiLlama chain total (info)",
                  sum(r["usd"] for r in stab_now), stab[lcd], tol_pct=5.0, hard=False)
    usdc_onchain = cchain.total_supply("0xB97EF9Ef8734C71904D8002F8b6Bc66Dd9c48a6E") / 1e6
    llama_usdc = next((r["usd"] for r in stab_now if r["symbol"] == "USDC"), None)
    rep.reconcile("usdc_onchain", "Native USDC: DefiLlama circulating vs token totalSupply (info; DefiLlama may include bridged USDC.e)",
                  llama_usdc, usdc_onchain, tol_pct=10.0, hard=False)
    tdays = S.day_range(min(tvl), lcd)
    out["defi"] = {
        "tvl": S.to_columns({"tvl": tvl}, tdays),
        "dex": S.to_columns({"volume": dex, "all_chains": {d: dex_all[d] for d in dex if d in dex_all}, "share_pct": share}, ddays),
        "dex_by_protocol": S.to_columns(by_cols, ddays),
        "stables": S.to_columns({"supply": stab}, S.day_range(min(stab), lcd)),
        "stables_now": stab_now[:15],
        "top_protocols": X.llama_top_protocols(15),
        "top_pools": X.top_pools(10),
    }
    for k, s in [("tvl", tvl), ("dex", dex), ("stables", stab)]:
        rep.sanity_nonneg(k, s)

    # ---------------------------------------------------------------- Market, upgrades
    out["market"] = S.to_columns({"price": px}, S.day_range(min(px), lcd))
    out["upgrades"] = [u for u in X.upgrades() if u["date"] <= today]

    # ---------------------------------------------------------------- KPIs (30d windows ending at lcd)
    def win(s, fn, days=30, shift=0):
        return fn(s, S.add_days(lcd, -shift), days)
    burn_usd_30 = win(fees_usd, S.window_sum)
    k = {
        "tx_30d_avg": (win(tx, S.window_mean), win(tx, S.window_mean, shift=30)),
        "active_30d_avg": (win(act, S.window_mean), win(act, S.window_mean, shift=30)),
        "burn_30d": (win(burn_c, S.window_sum), win(burn_c, S.window_sum, shift=30)),
        "burn_30d_usd": (burn_usd_30, win(fees_usd, S.window_sum, shift=30)),
        "tvl": (tvl[lcd], tvl.get(S.add_days(lcd, -30))),
        "stables": (stab[lcd], stab.get(S.add_days(lcd, -30))),
        "stake": (snap["total_stake"], vstake.get(S.add_days(lcd, -30), 0) + dstake.get(S.add_days(lcd, -30), 0)),
        "validators": (snap["validators"], vcount.get(S.add_days(lcd, -30))),
    }
    kpis = {name: {"value": _r(a), "prev": _r(b), "change_pct": _r(S.pct_change(a, b), 2)} for name, (a, b) in k.items()}
    kpis["burn_all_time"] = {"value": _r(cum_c_now + sum(cum_px.values())), "c_chain": _r(cum_c_now),
                             "c_through": lcd, "others_through": hub_burn_last}
    kpis["stake"]["pct_of_supply"] = _r(snap["stake_pct_of_supply"], 2)
    kpis["price"] = {"value": px[lcd], "prev": px.get(S.add_days(lcd, -30)),
                     "change_pct": _r(S.pct_change(px[lcd], px.get(S.add_days(lcd, -30))), 2)}
    out["kpis"] = kpis

    out["meta"] = {"generated_at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                   "last_complete_day": lcd,
                   "as_of": {"cchain": lcd, "burn_other_chains": hub_burn_last, "staking": lcd,
                             "staking_snapshot": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                             "defi": lcd, "price": lcd},
                   "keys_used": [n for n in ("AVAX_DATA_API_KEY",) if env_key(n)]}
    return out, rep


def checkable_reads(reads, key, hub_series, lcd, max_age=7):
    """(time, live value, Builder Hub day end before, day end after) for recent days that have all three."""
    out = []
    for d in sorted(reads):
        v, a, b = reads[d].get(key), hub_series.get(S.add_days(d, -1)), hub_series.get(d)
        if S.add_days(lcd, -max_age) < d <= lcd and None not in (v, a, b):
            out.append((reads[d]["at"], v, a, b))
    return out


def _record_stake_read(now, snap):
    """Keep one live stake read per day (last 30). Written on every run, also when validation later fails:
    otherwise a failed day would leave the next day with an old read, or none, to check."""
    path = os.path.join(CACHE, "stake_reads.json")
    reads = {}
    if os.path.exists(path):
        with open(path) as f:
            reads = json.load(f)
    reads[now.date().isoformat()] = {"at": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                                     "total_stake": round(snap["total_stake"], 2),
                                     "delegated_stake": round(snap["delegated_stake"], 2),
                                     "validators": snap["validators"]}
    reads = {d: reads[d] for d in sorted(reads)[-30:]}
    with open(path, "w") as f:
        json.dump(reads, f, indent=1)
    return reads


def _append_snapshot(now, snap):
    path = os.path.join(DATA, "staking_snapshots.csv")
    row = {"date": now.date().isoformat(), "validators": snap["validators"], "delegations": snap["delegations"],
           "total_stake": round(snap["total_stake"], 2), "nakamoto_third": snap["nakamoto_third"],
           "top10_share_pct": round(snap["top10_share_pct"], 3), "autorenew_validators": snap["autorenew_validators"],
           "uptime_below_90": snap["uptime_below_90"]}
    rows = []
    if os.path.exists(path):
        with open(path, newline="") as f:
            rows = [r for r in csv.DictReader(f) if r["date"] != row["date"]]
    rows.append({k: str(v) for k, v in row.items()})
    _pending_files[path] = rows
    return rows


_pending_files = {}


def publish(out, rep):
    """Write to a staging folder, then move each file into /data. Called only when validation passed."""
    stage = os.path.join(DATA, ".staging")
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    for name in ("meta", "kpis", "cchain", "burn", "staking", "l1", "defi", "market", "upgrades"):
        with open(os.path.join(stage, f"{name}.json"), "w") as f:
            json.dump(out[name], f, separators=(",", ":"), allow_nan=False)
    with open(os.path.join(stage, "validation.json"), "w") as f:
        json.dump(rep.as_dict(), f, indent=1, allow_nan=False)
    for name in os.listdir(stage):
        os.replace(os.path.join(stage, name), os.path.join(DATA, name))
    os.rmdir(stage)
    for path, rows in _pending_files.items():
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[-1]))
            w.writeheader()
            w.writerows(rows)


def write_health(status, rep, err=None):
    prev = {}
    p = os.path.join(DATA, "health.json")
    if os.path.exists(p):
        with open(p) as f:
            prev = json.load(f)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    h = {"status": status, "checked_at": now,
         "last_success": now if status == "ok" else prev.get("last_success"),
         "failed_checks": [c for c in (rep.checks if rep else []) if c["status"] == "fail"],
         "warnings": sum(1 for c in (rep.checks if rep else []) if c["status"] == "warn"),
         "error": err}
    with open(p, "w") as f:
        json.dump(h, f, indent=1)


def main():
    t = time.time()
    rep = None
    try:
        out, rep = build()
    except Exception as e:  # noqa: BLE001
        log(f"error: {type(e).__name__}: {e}")
        write_health("error", rep, f"{type(e).__name__}: {e}")
        return 1
    rep.print()
    if rep.failed():
        log("validation failed: keeping the last good data")
        with open(os.path.join(DATA, "validation_failed.json"), "w") as f:
            json.dump(rep.as_dict(), f, indent=1)
        write_health("failed", rep)
        return 2
    publish(out, rep)
    fp = os.path.join(DATA, "validation_failed.json")
    if os.path.exists(fp):
        os.remove(fp)
    write_health("ok", rep)
    log(f"ok in {time.time() - t:.0f}s, data through {out['meta']['last_complete_day']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
