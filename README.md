# Avalanche Monitor

Daily Avalanche network data: C-Chain activity, AVAX burned, staking, Avalanche L1s, DeFi and AVAX price.

Live: https://ali3n110.github.io/avalanche-monitor/

Every number on the page comes from a script in this repo. Headline metrics are cross-checked against a second, independent source on every run. If a hard check fails, nothing is published and the page keeps the last data that passed.

## How it works

```
GitHub Action (04:37 UTC daily)
  -> scripts/build_data.py
       fetch every source (retries, backoff, timeouts)
       derive series, cut at the last complete UTC day
       validate (cross-checks, gaps, negatives, 10x jumps, reconciliations)
       pass: write data/*.json atomically
       fail: keep data/ as it was, write data/health.json + data/validation_failed.json
  -> commit data/
GitHub Pages serves index.html + data/ (static, no backend, no keys in the browser)
```

Python standard library only. One front-end dependency: [uPlot](https://github.com/leeoniya/uPlot) (MIT), vendored in `assets/`.

## Sources

| Data | Source | Second source used for checks |
|---|---|---|
| C-Chain transactions, addresses, contracts, gas | Avalanche Builder Hub `chain-stats/43114` | Routescan daily tx (transactions) |
| C-Chain AVAX burned, blocks per day | C-Chain public RPC: burn address balance and block timestamps at each UTC midnight | Builder Hub `feesPaid`, Routescan daily fees |
| P-Chain, X-Chain and L1 validator fees, staking rewards | Builder Hub | none (single source, labelled) |
| Validators, delegations, stake (history) | Builder Hub `primary-network-stats` | P-Chain RPC `getCurrentValidators`, `getTotalStake` (latest day) |
| Stake concentration, auto-renew, expiries | P-Chain RPC live snapshot | none |
| L1 conversions, L1 validators | Avalanche Data API (Glacier) | none |
| TVL, DEX volume, stablecoins, protocols | DefiLlama | on-chain USDC totalSupply (info only) |
| Top pools | GeckoTerminal | none |
| AVAX-USD | Coinbase daily candles | CoinGecko, Kraken |
| Upgrade markers | avalanchego `upgrade/upgrade.go` (mainnet activation times) | none |

All sources work without an API key. `AVAX_DATA_API_KEY` (Avalanche Data API) is optional and only raises rate limits; if it is missing or expired the pipeline runs keyless.

## Rules the pipeline enforces

- UTC days. The current day is excluded everywhere until it ends.
- Units converted with integer arithmetic: nAVAX (1e9) on the P-Chain, wei (1e18) on the C-Chain, token decimals per contract.
- Weekly values use complete ISO weeks only. Flows are summed; daily distinct-address counts are averaged, never summed.
- Hard checks (fail the build): cross-source differences above tolerance, missing days, negative values, a 10x day-over-day move in the last 30 days, totals that do not reconcile.
- Soft checks (logged): known definition gaps between providers.

Tolerances and every comparison are in `data/validation.json` after each run.

## Run locally

```
python -m unittest discover -s tests -v
python scripts/backfill_cchain.py --from 2020-09-23     # first run only, about an hour
python scripts/build_data.py
python -m http.server 8000                              # open http://localhost:8000
```

## Known limitations

- Builder Hub's P-Chain, X-Chain and L1 fee series and its rewards series update about a month late. Charts that use them say how far they run.
- Builder Hub has no C-Chain values for 25 days in 2020 and 2021. On 21 of them the chain produced no block at all (proven by the day boundaries), so transactions are 0 (`tx_zero_block_days`). The other 4 come from Routescan (`tx_filled_days`). Other Builder Hub series stay empty on those days.
- The public C-Chain node keeps no state for the first weeks of the chain (to 2020-11-10) and cannot rebuild state around block 8,674,855, so RPC burn is missing for those days and for 2021-12-24 and 2021-12-25 (`burn_rpc_missing_days`).
- Active addresses, new addresses, contracts, deployers and gas are single-source (Builder Hub). Builder Hub counts token transfer recipients as active, so airdrop spam inflates active and new addresses. Example: 5.9M active addresses on 2026-04-25 with senders flat near 800K. `scripts/check_address_spike.py` samples 200 blocks of that day over the public RPC and finds about 3.8M token transfers, nearly all to one-off addresses, from four tokens named evmhub. That explains the spike but is a sample, not an exact recount.
- Builder Hub and Routescan daily transactions differ by more than 1% on 316 days, almost all in 2020 and 2021. Since 2022 only two days exceed 1%, both by about 1%. Only the last 30 days are a hard check.
- The P-Chain validator list and `getTotalStake` are separate calls and can briefly disagree. The build retries for an exact match, then accepts a gap of up to 0.01% and logs it as the `stake_list` warning. A larger gap stops the build.
- Delegation counts from Builder Hub (end of day) and the live P-Chain read can differ by several percent because delegations end continuously. Stake amounts are compared instead.
- Stake can really move by more than 1% in a day, and can dip and recover within one (validators end and restake hours later). The latest Builder Hub day end vs the live P-Chain read therefore warns above 1% and fails above 15%. Each live read is also compared, one day later, with the Builder Hub day ends around it: one read more than 1% outside that range warns, three in a row or more than 15% fails. So a source error between 1% and 15% shows as a warning at once and stops the build on the third day. The validator count works the same way with 2% and 10%. Live reads are kept in `data/cache/stake_reads.json`; those from 2026-12-19 to 2026-12-28 were filled in from this repository's git history.
- DefiLlama circulating stablecoin supply excludes issuer-held tokens, so it is lower than on-chain totalSupply for some tokens.
- Most active L1s come from Builder Hub, which indexes activity for only some chains.

## License

MIT. Not affiliated with Ava Labs or the Avalanche Foundation. Not financial advice.
