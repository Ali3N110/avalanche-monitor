"""P-Chain public RPC: live validator snapshot. Amounts in nAVAX."""
import time

from ..net import rpc
from ..units import navax_to_avax
from ..validate import diff_pct

P_RPC = "https://api.avax.network/ext/bc/P"
PRIMARY_SUBNET = "11111111111111111111111111111111LpoYY"
STAKE_TOL_PCT = 0.01   # largest accepted gap between the validator list and getTotalStake


def consistent_validators(log=print, attempts=6, wait=15):
    """getCurrentValidators and getTotalStake are separate calls and the P-Chain (or a different backend
    node) can move between them. Read total stake before and after the list and accept at once when the
    list sums to one of them (the Helicon dashboard race fix).

    If no attempt matches exactly, use the closest one, provided it is within STAKE_TOL_PCT. The build
    records the gap as a warning in validation.json. A larger gap still stops the build.
    Returns (validators, summed stake, stake reported by getTotalStake)."""
    best = None
    for i in range(attempts):
        t0 = int(rpc(P_RPC, "platform.getTotalStake", {"subnetID": PRIMARY_SUBNET})["weight"])
        vals = rpc(P_RPC, "platform.getCurrentValidators")["validators"]
        t1 = int(rpc(P_RPC, "platform.getTotalStake", {"subnetID": PRIMARY_SUBNET})["weight"])
        summed = sum(int(v["weight"]) + int(v["delegatorWeight"]) for v in vals)
        reported = min((t0, t1), key=lambda t: abs(summed - t))
        if summed == reported:
            return vals, summed, reported
        if best is None or abs(summed - reported) < abs(best[1] - best[2]):
            best = (vals, summed, reported)
        log(f"p-chain: stake mismatch on attempt {i + 1} ({(summed - reported) / 1e9:.2f} AVAX)")
        if i + 1 < attempts:
            time.sleep(wait)
    gap = diff_pct(best[1], best[2])
    if gap <= STAKE_TOL_PCT:
        log(f"p-chain: accepted the closest read, {gap:.6f}% apart (tolerance {STAKE_TOL_PCT}%)")
        return best
    raise RuntimeError(f"validator + delegated stake is {gap:.4f}% away from platform.getTotalStake "
                       f"after {attempts} attempts (tolerance {STAKE_TOL_PCT}%)")


def snapshot(now_ts, log=print):
    vals, total_navax, reported_navax = consistent_validators(log=log)
    supply = int(rpc(P_RPC, "platform.getCurrentSupply", {"subnetID": PRIMARY_SUBNET})["supply"])
    vfee = rpc(P_RPC, "platform.getValidatorFeeState", {})
    height = int(rpc(P_RPC, "platform.getHeight", {})["height"])

    stakes = sorted((int(v["weight"]) + int(v["delegatorWeight"]) for v in vals), reverse=True)
    total = sum(stakes)
    acc, n_third, n_half = 0, None, None
    for i, s in enumerate(stakes, 1):
        acc += s
        if n_third is None and acc * 3 >= total:
            n_third = i
        if n_half is None and acc * 2 >= total:
            n_half = i
    renewing = [v for v in vals if "nextPeriod" in v and int(v["nextPeriod"]) > 0]
    expiring = [v for v in vals if not ("nextPeriod" in v and int(v["nextPeriod"]) > 0)]
    exp = {"7d": [0, 0], "30d": [0, 0], "90d": [0, 0]}
    for v in expiring:
        left = (int(v["endTime"]) - now_ts) / 86400
        w = int(v["weight"]) + int(v["delegatorWeight"])
        for k, lim in (("7d", 7), ("30d", 30), ("90d", 90)):
            if left <= lim:
                exp[k][0] += 1
                exp[k][1] += w
    uptimes = [float(v["uptime"]) for v in vals if v.get("uptime") is not None]
    return {
        "p_height": height,
        "validators": len(vals),
        "delegations": sum(int(v["delegatorCount"]) for v in vals),
        "validator_stake": navax_to_avax(sum(int(v["weight"]) for v in vals)),
        "delegated_stake": navax_to_avax(sum(int(v["delegatorWeight"]) for v in vals)),
        "total_stake": navax_to_avax(total_navax),
        "total_stake_reported": navax_to_avax(reported_navax),
        "current_supply": navax_to_avax(supply),
        "stake_pct_of_supply": total_navax / supply * 100.0,
        "nakamoto_third": n_third,
        "validators_for_half": n_half,
        "top10_share_pct": sum(stakes[:10]) / total * 100.0,
        "autorenew_validators": len(renewing),
        "autorenew_stake": navax_to_avax(sum(int(v["weight"]) + int(v["delegatorWeight"]) for v in renewing)),
        "expiring": {k: {"validators": c, "stake": navax_to_avax(w)} for k, (c, w) in exp.items()},
        "uptime_below_90": sum(1 for u in uptimes if u < 90),
        "l1_validator_fee_price_navax_per_s": int(vfee["price"]),
    }
