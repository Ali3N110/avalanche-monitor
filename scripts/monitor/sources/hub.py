"""Avalanche Builder Hub stats API (build.avax.network/api). Keyless, cached 4h by the server."""
from ..net import http_json

HUB = "https://build.avax.network/api"


def to_map(obj):
    """Builder Hub series {'data': [{'date','value','timestamp'}]} -> {date: float}. Nulls dropped."""
    rows = obj["data"] if isinstance(obj, dict) else obj
    return {r["date"]: float(r["value"]) for r in rows if r.get("date") and r.get("value") is not None}


def chain_stats(chain_id=43114, time_range="all"):
    return http_json(f"{HUB}/chain-stats/{chain_id}?timeRange={time_range}", timeout=120)


def primary_network_stats():
    return http_json(f"{HUB}/primary-network-stats?timeRange=all", timeout=120)


def gas_history(days=365):
    return http_json(f"{HUB}/gas-history/43114?days={days}", timeout=120)


def overview_stats(time_range="30d"):
    return http_json(f"{HUB}/overview-stats?timeRange={time_range}", timeout=120)
