/* Avalanche Monitor front end. No framework; uPlot for charts. All dates are UTC days ("YYYY-MM-DD"). */
(function () {
  'use strict';
  const D = {};                 // loaded data files
  const charts = new Map();     // id -> {u, el, spec}
  const S = { range: 365, grain: 'd', markers: true };
  const Q = new URLSearchParams(location.search);
  const EAGER = Q.get('render') === 'all';   // test mode: draw every chart at once, no lazy loading
  const $ = (s, r = document) => r.querySelector(s);
  const DAY = 86400;

  // ------------------------------------------------------------------ formatting
  const cmp = new Intl.NumberFormat('en', { notation: 'compact', maximumFractionDigits: 2 });
  const int = new Intl.NumberFormat('en', { maximumFractionDigits: 0 });
  function num(v) {
    if (v == null || !isFinite(v)) return 'n/a';
    const a = Math.abs(v);
    if (a === 0) return '0';
    if (a < 1) return v.toPrecision(2);
    if (a < 1000) return (Math.round(v * 100) / 100).toString();
    return cmp.format(v);
  }
  function fmt(v, unit) {
    if (v == null || !isFinite(v)) return 'n/a';
    switch (unit) {
      case 'usd': return '$' + num(v);
      case 'price': return '$' + v.toFixed(2);
      case 'avax': return num(v) + ' AVAX';
      case 'avax_fine': return (Math.abs(v) < 1 ? v.toPrecision(3) : num(v)) + ' AVAX';
      case 'pct': return v.toFixed(2) + '%';
      case 'navax': return v.toFixed(2) + ' nAVAX';
      case 's': return v.toFixed(2) + ' s';
      case 'tps': return v.toFixed(2);
      default: return num(v);
    }
  }
  const tsOf = d => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10)) / 1000;
  const dOf = ts => new Date(ts * 1000).toISOString().slice(0, 10);
  const addDays = (d, n) => dOf(tsOf(d) + n * DAY);
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  // Fixed order, validated for colour vision deficiency (scripts in the dataviz check); slot 9 is the neutral for 'Other'.
  const COLORS = ['--s1', '--s2', '--s3', '--s4', '--s5', '--s6', '--s7', '--s8', '--s9'];
  // Soft vertical fade under a lone line, in the series colour.
  const fade = color => u => { const b = u.bbox; if (!b || !isFinite(b.top) || !isFinite(b.height) || b.height <= 0) return color + '20'; const g = u.ctx.createLinearGradient(0, b.top, 0, b.top + b.height); g.addColorStop(0, color + '40'); g.addColorStop(1, color + '00'); return g; };

  // ------------------------------------------------------------------ chart specs
  // agg: how a daily column becomes weekly. sum = flows; mean = daily distinct counts and rates; last = levels.
  const M = (def, src, notes) => ({ def, src, notes });
  const SRC = {
    hub: 'Avalanche Builder Hub, build.avax.network/api/chain-stats/43114',
    hubp: 'Avalanche Builder Hub, build.avax.network/api/primary-network-stats',
    rpc: 'Avalanche C-Chain public RPC (archive), api.avax.network/ext/bc/C/rpc',
    llama: 'DefiLlama, api.llama.fi',
    stables: 'DefiLlama, stablecoins.llama.fi',
    cb: 'Coinbase Exchange AVAX-USD daily candles',
    glacier: 'Avalanche Data API, glacier-api.avax.network',
  };
  const SPECS = {
    tx: { file: 'cchain', title: 'Transactions', unit: 'count', type: 'bar', series: [{ k: 'tx', label: 'Transactions', agg: 'sum' }],
      m: M('Transactions included in C-Chain blocks per UTC day, successful and failed.', SRC.hub + '. Cross-checked daily against Routescan (Snowtrace).',
        'Builder Hub has no value for 25 days between Sep 2020 and Jun 2021; those days are filled from Routescan and listed in the data file (tx_filled_days).') },
    tps: { file: 'cchain', title: 'Average TPS', unit: 'tps', series: [{ k: 'tps', label: 'TPS', agg: 'mean', wk: A => A('tx', 'sum').map(v => v == null ? null : v / (7 * DAY)) }],
      m: M('Transactions in the period divided by the seconds in the period (86,400 per day). This is an average, not a peak.', SRC.hub, 'Weekly view divides the weekly total by 604,800 seconds.') },
    active: { file: 'cchain', title: 'Active addresses', unit: 'count', series: [{ k: 'active_addresses', label: 'Active addresses', agg: 'mean' }, { k: 'active_senders', label: 'Active senders', agg: 'mean' }],
      m: M('Active addresses: distinct addresses that sent or received something that day, as counted by Builder Hub, which includes token transfer recipients. Active senders: distinct addresses that sent a transaction.', SRC.hub,
        'Single source. Mass token airdrops to fresh addresses inflate active and new addresses without any new users. On 2026-04-25 a 200-block sample over the public RPC shows about 3.8M token transfers, nearly all to one-off addresses, from four tokens named evmhub, while senders stayed near 800K (scripts/check_address_spike.py). Use active senders for user activity. Weekly view is the average of daily values, because one address active on several days would be counted several times by a sum.') },
    new_addresses: { file: 'cchain', title: 'New addresses', unit: 'count', type: 'bar', series: [{ k: 'new_addresses', label: 'New addresses', agg: 'sum' }],
      m: M('Daily change in Builder Hub cumulative addresses: addresses seen for the first time.', SRC.hub, 'Single source. Token airdrop spam shows up here as millions of new addresses in a day (see Active addresses). Days whose previous day is missing are left empty instead of showing a multi-day jump.') },
    contracts: { file: 'cchain', title: 'Contracts deployed and deployers', unit: 'count', series: [{ k: 'contracts', label: 'Contracts deployed', agg: 'sum' }, { k: 'deployers', label: 'Distinct deployers (daily avg in weekly view)', agg: 'mean' }],
      m: M('Contracts created that day, including contracts created by other contracts (factories). Deployers: distinct addresses that created at least one contract that day.', SRC.hub, 'Single source.') },
    cum_contracts: { file: 'cchain', title: 'Contracts and deployers, all time', unit: 'count', series: [{ k: 'cum_contracts', label: 'Contracts', agg: 'last' }, { k: 'cum_deployers', label: 'Distinct deployers', agg: 'last' }], log: true,
      m: M('Running totals at the end of each day. Deployers are counted once each, all time.', SRC.hub, 'Log scale. The Dune version added up weekly distinct deployers, which counted the same deployer every week.') },
    gas_used: { file: 'cchain', title: 'Gas used', unit: 'count', type: 'bar', series: [{ k: 'gas_used', label: 'Gas used', agg: 'sum' }],
      m: M('Total gas consumed by C-Chain transactions per day.', SRC.hub, 'Single source.') },
    gas_price: { file: 'cchain', title: 'Mean gas price', unit: 'navax', series: [{ k: 'gas_price_mean_navax', label: 'Mean gas price', agg: 'mean' }], log: true,
      m: M('Average gas price paid per transaction, in nAVAX (1 nAVAX = 1 gwei).', SRC.hub, 'A mean is pulled up by a few very high bids; the typical (median) price is usually much lower. Log scale.') },
    blocks: { file: 'cchain', title: 'Blocks produced', unit: 'count', type: 'bar', series: [{ k: 'blocks', label: 'Blocks', agg: 'sum' }],
      m: M('Blocks per UTC day: first block at or after the next day 00:00 UTC minus first block at or after this day 00:00 UTC.', SRC.rpc, 'Exact. Reconciled against the total block height range on every run.') },
    block_interval: { file: 'cchain', title: 'Average block interval', unit: 's', series: [{ k: 'block_interval_s', label: 'Seconds per block', agg: 'mean', wk: A => A('blocks', 'sum').map(v => v ? 7 * DAY / v : null) }],
      m: M('Seconds in the day divided by blocks produced.', SRC.rpc, 'The C-Chain only makes a block when there are transactions, so this reflects demand as much as speed. It is not finality time.') },

    burn_c: { file: 'burn', title: 'AVAX burned on the C-Chain', unit: 'avax', type: 'bar', series: [{ k: 'c_chain', label: 'AVAX burned', agg: 'sum' }],
      m: M('Change in the balance of the C-Chain burn address 0x0100000000000000000000000000000000000000 over the UTC day. All C-Chain transaction fees go to this address, which nobody controls.', SRC.rpc,
        'Cross-checked daily against Builder Hub fees and Routescan fees. Includes any AVAX sent to the address directly. The public node keeps no state for the first weeks of the chain (to 2020-11-10) and cannot rebuild the state at block 8,674,855, so those days and 2021-12-24 and 2021-12-25 are empty.') },
    burn_usd: { file: 'burn', title: 'C-Chain fees in USD', unit: 'usd', type: 'bar', series: [{ k: 'c_chain_usd', label: 'USD', agg: 'sum' }],
      m: M('Daily AVAX burned times the AVAX-USD close of the same UTC day.', SRC.rpc + '; ' + SRC.cb, 'Starts 2021-10-01, the first Coinbase daily candle.') },
    burn_cum: { file: 'burn', title: 'AVAX burned on the C-Chain, all time', unit: 'avax', series: [{ k: 'c_chain_cum', label: 'Cumulative burn', agg: 'last' }],
      m: M('Burn address balance at the end of each day.', SRC.rpc, 'Exact on-chain value.') },
    fee_per_tx: { file: 'burn', title: 'Average fee per transaction', unit: 'avax_fine', series: [{ k: 'fee_per_tx', label: 'AVAX per tx', agg: 'mean', wk: A => ratio(A('c_chain', 'sum'), A('tx', 'sum')) }], log: true,
      m: M('AVAX burned divided by transactions, per day.', SRC.rpc + '; ' + SRC.hub, 'Weekly view is weekly burn divided by weekly transactions, not an average of daily ratios. Log scale.') },
    burn_by_chain: { file: 'burn', title: 'AVAX burned by chain', unit: 'avax', type: 'stack', series: [{ k: 'c_chain', label: 'C-Chain', agg: 'sum' }, { k: 'p_chain', label: 'P-Chain fees', agg: 'sum' }, { k: 'x_chain', label: 'X-Chain fees', agg: 'sum' }, { k: 'l1_validator_fees', label: 'L1 validator fees', agg: 'sum' }],
      m: M('Fees burned on each chain of the Primary Network, plus the continuous fee L1 validators pay (ACP-77, since Etna).', 'C-Chain: ' + SRC.rpc + '. Others: ' + SRC.hub + ' (pChainFeesDaily, xChainFeesDaily, validatorFeesDaily).',
        'Builder Hub updates the P-Chain, X-Chain and L1 fee series about a month late, so this chart ends at their last day (shown in the subtitle).'), endKey: 'hub_burn_last' },
    net_emissions: { file: 'burn', title: 'Staking rewards vs AVAX burned', unit: 'avax', series: [{ k: 'rewards', label: 'Staking rewards', agg: 'sum' }, { k: 'net_emissions', label: 'Net new supply (rewards minus burn)', agg: 'sum' }],
      m: M('Rewards: AVAX paid to validators and delegators whose staking period ended that day. Net: rewards minus AVAX burned on all chains.', SRC.hubp + '; burn as in the chart above.',
        'Rewards are recorded when a staking period ends, so daily values are lumpy. This is not a yield. Ends at the last day of the Builder Hub burn series.'), endKey: 'hub_burn_last' },

    stake: { file: 'staking', title: 'AVAX staked', unit: 'avax', type: 'stack', series: [{ k: 'validator_stake', label: 'Validator stake', agg: 'last' }, { k: 'delegated_stake', label: 'Delegated stake', agg: 'last' }],
      m: M('Stake on Primary Network validators at the end of each day, split into the validators\' own stake and stake delegated to them.', SRC.hubp + '. Latest day cross-checked against P-Chain platform.getTotalStake.', 'Liquid staking tokens are counted through the validators they stake with, not separately.') },
    validators: { file: 'staking', title: 'Primary Network validators', unit: 'count', series: [{ k: 'validators', label: 'Validators', agg: 'last' }],
      m: M('Validators in the current validator set at the end of each day.', SRC.hubp + '. Latest day cross-checked against P-Chain platform.getCurrentValidators.', 'A validator that restakes after its period ends can appear with a new start time; this chart counts validators, not new ones.') },
    delegations: { file: 'staking', title: 'Active delegations', unit: 'count', series: [{ k: 'delegations', label: 'Delegations', agg: 'last' }],
      m: M('Active delegations at the end of each day. One address can hold several delegations.', SRC.hubp, 'This counts delegations, not unique delegators.') },

    l1_cum: { file: 'l1', title: 'Subnets converted to L1s', unit: 'count', series: [{ k: 'l1s_cumulative', label: 'L1s, all time', agg: 'last' }, { k: 'conversions', label: 'Converted that day', agg: 'sum', bars: true }],
      m: M('Subnets converted to sovereign L1s with ConvertSubnetToL1Tx (ACP-77, since Etna), by the UTC day of the conversion transaction.', SRC.glacier, 'Counts conversions, not activity: many L1s have no funded validator.') },
    l1_fees: { file: 'l1', path: 'fees_daily', title: 'L1 validator fees burned', unit: 'avax', type: 'bar', series: [{ k: 'l1_validator_fees', label: 'AVAX', agg: 'sum' }],
      m: M('Continuous fee paid by L1 validators to the P-Chain, which is burned.', SRC.hub + ' (validatorFeesDaily).', 'Updated about a month late by Builder Hub, so the chart ends at its last day (shown in the subtitle).'), endKey: 'fees_last' },

    tvl: { file: 'defi', path: 'tvl', title: 'DeFi TVL', unit: 'usd', series: [{ k: 'tvl', label: 'TVL', agg: 'last' }],
      m: M('Total value locked in DeFi protocols on Avalanche, as DefiLlama counts it (excludes liquid staking and double counted lending by default).', SRC.llama + '/v2/historicalChainTvl/Avalanche', 'Single source. Moves with token prices as well as deposits.') },
    dex: { file: 'defi', path: 'dex', title: 'DEX volume', unit: 'usd', type: 'bar', series: [{ k: 'volume', label: 'Volume', agg: 'sum' }],
      m: M('Spot DEX trading volume on Avalanche per day.', SRC.llama + '/overview/dexs/Avalanche', 'Single source. Trade and trader counts are not shown: no free source covers them.') },
    dex_share: { file: 'defi', path: 'dex', title: 'Avalanche share of DEX volume', unit: 'pct', series: [{ k: 'share_pct', label: 'Share of all chains', agg: 'mean', wk: A => ratio(A('volume', 'sum'), A('all_chains', 'sum'), 100) }],
      m: M('Avalanche DEX volume divided by DEX volume across all chains DefiLlama tracks.', SRC.llama + '/overview/dexs', 'Weekly view divides weekly totals.') },
    dex_by: { file: 'defi', path: 'dex_by_protocol', title: 'DEX volume by protocol', unit: 'usd', type: 'stack', auto: true, wide: true,
      m: M('Daily volume for the 8 largest DEXs of the last 90 days; all others grouped.', SRC.llama + '/overview/dexs/Avalanche (protocol breakdown)', 'Protocol versions are listed separately as DefiLlama reports them.') },
    stables: { file: 'defi', path: 'stables', title: 'Stablecoin supply', unit: 'usd', series: [{ k: 'supply', label: 'USD-pegged supply', agg: 'last' }],
      m: M('USD value of USD-pegged stablecoins circulating on Avalanche.', SRC.stables + '/stablecoincharts/Avalanche',
        'DefiLlama circulating supply excludes tokens the issuer holds unreleased, so it can be far below the on-chain totalSupply (USDT especially).') },

    price: { file: 'market', title: 'AVAX price', unit: 'price', series: [{ k: 'price', label: 'AVAX-USD close', agg: 'last' }], log: true,
      m: M('Daily close (00:00 UTC next day) of AVAX-USD.', SRC.cb + '. Cross-checked against CoinGecko and Kraken.', 'Starts 2021-10-01, the first Coinbase daily candle. Log scale.') },
  };

  // Single-line UTC tick labels: "Dec 5" for short ranges, month names with the year on January otherwise.
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function xVal(u, splits, ai, space, incr) {
    return splits.map(ts => {
      const d = new Date(ts * 1000), m = d.getUTCMonth();
      if (incr < 28 * DAY) return `${MON[m]} ${d.getUTCDate()}`;
      if (incr >= 365 * DAY) return String(d.getUTCFullYear());
      return m === 0 ? String(d.getUTCFullYear()) : MON[m];
    });
  }

  function ratio(a, b, k = 1) { return a.map((v, i) => (v == null || !b[i]) ? null : v / b[i] * k); }

  // ------------------------------------------------------------------ data
  const cache = {};
  function load(name) {
    if (!cache[name]) cache[name] = fetch('data/' + name + '.json', { cache: 'no-cache' }).then(r => {
      if (!r.ok) throw new Error(name + ': HTTP ' + r.status);
      return r.json();
    }).then(j => (D[name] = j));
    return cache[name];
  }
  // Column access fails loudly with the missing name instead of a vague TypeError.
  function cols(spec) {
    const f = D[spec.file], c = spec.path ? f && f[spec.path] : f;
    if (!c || !c.dates) throw new Error(`${spec.file}.json has no ${spec.path || 'dates'} block`);
    return new Proxy(c, { get: (t, k) => {
      if (typeof k === 'string' && !(k in t)) throw new Error(`column '${k}' missing in ${spec.file}.json${spec.path ? ' / ' + spec.path : ''}`);
      return t[k];
    } });
  }
  function seriesOf(spec) {
    if (!spec.auto) return spec.series;
    return Object.keys(cols(spec)).filter(k => k !== 'dates').map(k => ({ k, label: k, agg: 'sum' }));
  }

  // Weekly: ISO weeks (Mon-Sun), complete weeks only.
  function weekly(dates, col, how) {
    const out = new Map();
    for (let i = 0; i < dates.length; i++) {
      const d = dates[i], wd = (new Date(tsOf(d) * 1000).getUTCDay() + 6) % 7, wk = addDays(d, -wd);
      if (!out.has(wk)) out.set(wk, []);
      out.get(wk).push(col[i]);
    }
    const keys = [], vals = [];
    for (const [wk, v] of out) {
      if (v.length !== 7 || v.some(x => x == null)) { keys.push(wk); vals.push(null); continue; }
      keys.push(wk);
      vals.push(how === 'sum' ? v.reduce((a, b) => a + b, 0) : how === 'mean' ? v.reduce((a, b) => a + b, 0) / 7 : v[6]);
    }
    return { keys, vals };
  }
  window.__weekly = weekly; // exposed for tests

  function frame(spec) {
    const c = cols(spec);
    let dates = c.dates;
    const end = spec.endKey && D[spec.file][spec.endKey];
    if (end) dates = dates.filter(d => d <= end);
    const n = dates.length;
    const ser = seriesOf(spec);
    let x, ys;
    if (S.grain === 'w') {
      const wk = weekly(dates, c[ser[0].k].slice(0, n), 'sum').keys;
      const A = (k, how) => weekly(dates, c[k].slice(0, n), how).vals;
      x = wk; ys = ser.map(s => s.wk ? s.wk(A) : A(s.k, s.agg));
      // drop trailing incomplete week
      while (x.length && ys.every(y => y[x.length - 1] == null)) { x = x.slice(0, -1); ys = ys.map(y => y.slice(0, -1)); }
    } else {
      x = dates; ys = ser.map(s => c[s.k].slice(0, n));
    }
    if (S.range) {
      const last = dates[n - 1], cutoff = addDays(last, -(S.range - 1));
      const from = S.grain === 'w' ? addDays(cutoff, -6) : cutoff;
      const i0 = x.findIndex(d => d >= from);
      if (i0 > 0) { x = x.slice(i0); ys = ys.map(y => y.slice(i0)); }
    }
    let first = 0;
    while (first < x.length && ys.every(y => y[first] == null)) first++;
    x = x.slice(first); ys = ys.map(y => y.slice(first));
    return { x, ys, ser };
  }

  // ------------------------------------------------------------------ rendering
  function markersPlugin() {
    return {
      hooks: {
        draw: u => {
          if (!S.markers || !D.upgrades) return;
          const ctx = u.ctx, { top, height, left, width } = u.bbox, dpr = devicePixelRatio || 1;
          ctx.save();
          ctx.strokeStyle = css('--muted'); ctx.fillStyle = css('--muted');
          ctx.setLineDash([4 * dpr, 4 * dpr]); ctx.lineWidth = dpr;
          ctx.font = `${11 * dpr}px system-ui,sans-serif`;
          let lastX = -1e9;
          for (const up of D.upgrades) {
            const t = Date.parse(up.time) / 1000;
            const px = u.valToPos(t, 'x', true);
            if (px < left || px > left + width) continue;
            ctx.beginPath(); ctx.moveTo(px, top); ctx.lineTo(px, top + height); ctx.stroke();
            if (px - lastX > 60 * dpr) { ctx.fillText(up.name.replace('Apricot Phase ', 'AP'), px + 3 * dpr, top + 12 * dpr); lastX = px; }
          }
          ctx.restore();
        },
      },
    };
  }

  function render(id) {
    const rec = charts.get(id); if (!rec) return;
    const { spec, plotEl } = rec;
    if (rec.u) { rec.u.destroy(); rec.u = null; }
    const f = frame(spec);
    plotEl.innerHTML = '';
    if (!f.x.length) { plotEl.innerHTML = '<p class="note">No data in this range.</p>'; return; }
    const xs = f.x.map(tsOf);
    const stacked = spec.type === 'stack';
    let ys = f.ys;
    if (stacked) {   // draw cumulative layers, report raw values in the legend
      const acc = new Array(xs.length).fill(0);
      ys = f.ys.map(y => y.map((v, i) => (acc[i] += (v || 0))));
    }
    const raw = f.ys;
    const muted = css('--muted'), grid = css('--grid');
    const bar = uPlot.paths && uPlot.paths.bars ? uPlot.paths.bars({ size: [0.85, 24], gap: 1 }) : null;
    const series = [{ label: 'Date (UTC)', value: (u, v) => v == null ? '' : (S.grain === 'w' ? 'Week of ' : '') + dOf(v) }];
    f.ser.forEach((s, i) => {
      const color = css(COLORS[i % COLORS.length]);
      const isBar = (spec.type === 'bar' || s.bars) && bar;
      series.push({
        label: s.label, stroke: color, width: isBar ? 0 : 2,
        fill: isBar ? color : (stacked ? color + '55' : (f.ser.length === 1 ? fade(color) : undefined)),
        paths: isBar ? bar : undefined, points: { show: false },
        scale: s.bars ? 'y2' : 'y',
        value: (u, v, si, di) => di == null ? '' : fmt(raw[si - 1][di], spec.unit),
      });
    });
    if (stacked) series.slice(1).reverse(); // order kept; layers are cumulative
    const axisVal = (u, vals) => vals.map(v => v == null ? '' : fmt(v, spec.unit).replace(' AVAX', '').replace(' nAVAX', ''));
    const axes = [
      { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { stroke: grid }, size: 34, values: xVal },
      { stroke: muted, grid: { stroke: grid, width: 1 }, ticks: { show: false }, size: 58, values: axisVal },
    ];
    const scales = { x: { time: true }, y: spec.log ? { distr: 3 } : { range: (u, mn, mx) => [Math.min(0, mn), mx * 1.05 || 1] } };
    if (f.ser.some(s => s.bars)) { scales.y2 = { range: (u, mn, mx) => [0, mx * 3 || 1] }; axes.push({ scale: 'y2', show: false }); }
    const opts = {
      width: plotEl.clientWidth || 600, height: window.innerWidth < 560 ? 210 : 240,
      tzDate: ts => uPlot.tzDate(new Date(ts * 1000), 'Etc/UTC'),
      scales, axes, series,
      cursor: { drag: { x: false, y: false }, points: { size: 6 } },
      legend: { live: true },
      plugins: [markersPlugin()],
    };
    const data = [xs, ...(stacked ? ys.slice() : ys)];
    if (stacked) { // draw top layer first so lower layers stay visible
      const order = ys.map((_, i) => i).reverse();
      opts.series = [series[0], ...order.map(i => series[i + 1])];
      const rawRev = order.map(i => raw[i]);
      opts.series.slice(1).forEach((s, j) => { s.value = (u, v, si, di) => di == null ? '' : fmt(rawRev[si - 1][di], spec.unit); });
      data.splice(1, data.length - 1, ...order.map(i => ys[i]));
    }
    rec.u = new uPlot(opts, data, plotEl);
    const lastI = f.x.length - 1;
    rec.card.querySelector('.plot').setAttribute('aria-label',
      `${spec.title}. ${f.x[0]} to ${f.x[lastI]}. Latest: ` + f.ser.map((s, i) => `${s.label} ${fmt(raw[i][lastI], spec.unit)}`).join(', '));
    const sub = rec.card.querySelector('.unit');
    sub.textContent = unitLabel(spec) + (spec.endKey ? ` · through ${D[spec.file][spec.endKey]}` : '') + (S.grain === 'w' ? ' · weekly' : ' · daily');
  }

  function unitLabel(spec) {
    return { usd: 'USD', price: 'USD per AVAX', avax: 'AVAX', avax_fine: 'AVAX', pct: 'percent', navax: 'nAVAX', s: 'seconds', tps: 'transactions per second', count: 'count' }[spec.unit] || '';
  }

  function csv(id) {
    const { spec } = charts.get(id), f = frame(spec);
    const head = ['date_utc', ...f.ser.map(s => s.label.replace(/,/g, ''))];
    const lines = [head.join(',')].concat(f.x.map((d, i) => [d, ...f.ys.map(y => y[i] == null ? '' : y[i])].join(',')));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([lines.join('\n')], { type: 'text/csv' }));
    a.download = `avalanche-monitor-${id}-${S.grain === 'w' ? 'weekly' : 'daily'}.csv`;
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function card(id) {
    const spec = SPECS[id];
    const el = document.createElement('article');
    el.className = 'card' + (spec.wide ? ' wide' : '');
    el.id = 'c-' + id;
    el.innerHTML = `<h3>${spec.title}</h3><div class="unit">${unitLabel(spec)}</div>
      <div class="plot" role="img" aria-label="${spec.title}"><div class="skel"></div></div>
      <div class="tools"><details><summary>Method</summary>
        <p><b>Definition.</b> ${spec.m.def}</p><p><b>Source.</b> ${spec.m.src}</p><p><b>Grain.</b> UTC day; weekly view uses complete ISO weeks.</p><p><b>Notes.</b> ${spec.m.notes}</p></details>
        <button class="csv" type="button">CSV</button></div>`;
    el.querySelector('.csv').addEventListener('click', () => csv(id));
    charts.set(id, { spec, card: el, plotEl: el.querySelector('.plot') });
    return el;
  }

  // Draw a chart only when its card nears the viewport, one per frame, so first load stays responsive.
  const queue = [];
  let pumping = false;
  function pump() {
    if (!queue.length) { pumping = false; return; }
    pumping = true;
    const id = queue.shift();
    try { render(id); } catch (e) { fail(id, e); }
    if (window.requestIdleCallback) requestIdleCallback(pump, { timeout: 120 }); else setTimeout(pump, 16);
  }
  // A chart that cannot be drawn says so in its card; the others keep drawing.
  function fail(id, e) {
    console.error('chart ' + id + ':', e);
    const r = charts.get(id); if (!r) return;
    if (r.u) { try { r.u.destroy(); } catch (_) { /* ignore */ } r.u = null; }
    r.plotEl.innerHTML = '<p class="err chart-error">This chart could not be drawn. The other charts are not affected.</p>';
  }
  function enqueue(id) { if (!queue.includes(id)) queue.push(id); if (!pumping) pump(); }
  const cardIO = 'IntersectionObserver' in window ? new IntersectionObserver(es => es.forEach(e => {
    if (!e.isIntersecting) return;
    const id = e.target.id.slice(2);
    cardIO.unobserve(e.target);
    charts.get(id).seen = true;
    enqueue(id);
  }), { rootMargin: '200px 0px' }) : null;
  function lazyRender(id) { const r = charts.get(id); if (cardIO && !EAGER) cardIO.observe(r.card); else { r.seen = true; enqueue(id); } }

  function renderAll() { for (const [id, r] of charts) if (D[r.spec.file] && (r.seen || !cardIO || EAGER)) enqueue(id); }

  // ------------------------------------------------------------------ sections
  function initSection(sec) {
    const grid = sec.querySelector('.grid');
    if (grid) grid.dataset.charts.split(',').forEach(id => grid.appendChild(card(id)));
    let started = false;
    const go = () => {
      if (started) return; started = true;
      const files = (sec.dataset.files || '').split(',').filter(Boolean);
      Promise.all(files.concat(['upgrades']).map(load)).then(() => {
        if (grid) grid.dataset.charts.split(',').forEach(lazyRender);
        extras(sec.id);
      }).catch(e => { sec.insertAdjacentHTML('beforeend', `<p class="err">Could not load data: ${e.message}</p>`); });
    };
    if ('IntersectionObserver' in window && !EAGER) {
      const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { go(); io.disconnect(); } }, { rootMargin: '400px 0px' });
      io.observe(sec);
    } else go();
    if (location.hash === '#' + sec.id) go();
  }

  const fact = (v, label) => `<div class="fact"><b>${v}</b><span>${label}</span></div>`;
  function table(caption, head, rows, note) {
    return `<div class="card"><table><caption>${caption}</caption><thead><tr>${head.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead>
      <tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>${note ? `<p class="note">${note}</p>` : ''}</div>`;
  }
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

  function extras(id) {
    if (id === 'staking') {
      const s = D.staking.snapshot, at = D.meta ? D.meta.as_of.staking_snapshot.replace('T', ' ').replace('Z', '') : '';
      $('#staking-snap').innerHTML =
        fact(fmt(s.total_stake, 'avax'), `Staked now, ${s.stake_pct_of_supply.toFixed(2)}% of current supply`) +
        fact(int.format(s.validators), 'Validators now') +
        fact(String(s.nakamoto_third), 'Validators holding one third of stake') +
        fact(s.top10_share_pct.toFixed(2) + '%', 'Stake share of the 10 largest validators') +
        fact(`${s.expiring['30d'].validators}`, `Validators ending within 30 days without auto-renew (${fmt(s.expiring['30d'].stake, 'avax')})`) +
        fact(`${s.autorenew_validators}`, 'Validators set to auto-renew (ACP-236)') +
        fact(`${s.uptime_below_90}`, 'Validators below 90% uptime, as seen by the public API node') +
        `<p class="note" style="grid-column:1/-1">Live P-Chain snapshot taken ${at} UTC. Supply is platform.getCurrentSupply, an upper bound that does not subtract burned AVAX. Stake concentration counts each validator's own plus delegated stake. Many validators stake for short periods (2 to 30 days) and restake by hand, so a period ending is not the same as a validator leaving.</p>`;
    }
    if (id === 'l1s') {
      const l = D.l1;
      $('#l1-facts').innerHTML = fact(int.format(l.l1s_total), 'Subnets converted to L1') +
        fact(int.format(l.l1s_with_funded_validator), 'L1s with at least one funded validator') +
        fact(int.format(l.l1_validators_funded), `Funded L1 validators (of ${int.format(l.l1_validators)} registered)`) +
        fact(fmt(l.l1_validator_balance_avax, 'avax'), 'AVAX prepaid by L1 validators for fees');
      $('#l1-table').innerHTML = table('Most active L1s, last 24 hours', ['Chain', 'Transactions', 'Active addresses', 'Validators'],
        l.top_chains.map(c => [esc(c.name), num(c.tx), num(c.active_addresses), num(c.validators)]),
        `Source: Builder Hub overview-stats. It reports activity only for chains it indexes (${l.top_chains_coverage ? l.top_chains_coverage.indexed + ' of ' + l.top_chains_coverage.total : 'some'}), so this is not a full ranking.`);
    }
    if (id === 'defi') {
      const d = D.defi, tot = d.stables_now.reduce((a, r) => a + r.usd, 0);
      $('#defi-tables').innerHTML =
        table('Stablecoins on Avalanche', ['Stablecoin', 'Backing', 'Supply', 'Share'],
          d.stables_now.slice(0, 10).map(r => [esc(r.symbol), esc(r.backing || ''), fmt(r.usd, 'usd'), (r.usd / tot * 100).toFixed(1) + '%']),
          'DefiLlama circulating supply, latest. Share of the listed USD-pegged total.') +
        table('Largest protocols by TVL', ['Protocol', 'Category', 'TVL on Avalanche'],
          d.top_protocols.slice(0, 10).map(r => [esc(r.name), esc(r.category || ''), fmt(r.tvl, 'usd')]), 'DefiLlama, latest. Centralized exchanges excluded.') +
        table('Top pools, last 24 hours', ['Pool', 'DEX', 'Volume 24h', 'Liquidity'],
          d.top_pools.map(r => [esc(r.pool), esc(r.dex || ''), fmt(r.volume_24h, 'usd'), fmt(r.liquidity, 'usd')]), 'GeckoTerminal, rolling 24 hours at refresh time, not a UTC day.');
    }
  }

  // ------------------------------------------------------------------ KPIs and health
  function chg(p, label) {
    if (p == null) return `<span class="sub">${label}</span>`;
    const cls = p > 0 ? 'up' : p < 0 ? 'down' : '';
    return `<span class="sub"><span class="${cls}">${p > 0 ? '+' : ''}${p.toFixed(1)}%</span> ${label}</span>`;
  }
  function kpis() {
    const k = D.kpis, m = D.meta;
    const cards = [
      ['Transactions per day', fmt(k.tx_30d_avg.value, 'count'), chg(k.tx_30d_avg.change_pct, '30-day average vs prior 30 days')],
      ['Active addresses per day', fmt(k.active_30d_avg.value, 'count'), chg(k.active_30d_avg.change_pct, '30-day average vs prior 30 days')],
      ['AVAX burned, last 30 days', fmt(k.burn_30d.value, 'avax'), chg(k.burn_30d.change_pct, `vs prior 30 days · ${fmt(k.burn_30d_usd.value, 'usd')}`)],
      ['AVAX burned, all time', fmt(k.burn_all_time.value, 'avax'), `<span class="sub">C-Chain to ${k.burn_all_time.c_through}, P/X/L1 fees to ${k.burn_all_time.others_through}</span>`],
      ['AVAX staked', fmt(k.stake.value, 'avax'), chg(k.stake.change_pct, `vs 30 days ago · ${k.stake.pct_of_supply}% of supply`)],
      ['Validators', int.format(k.validators.value), chg(k.validators.change_pct, 'vs 30 days ago')],
      ['DeFi TVL', fmt(k.tvl.value, 'usd'), chg(k.tvl.change_pct, 'vs 30 days ago')],
      ['Stablecoin supply', fmt(k.stables.value, 'usd'), chg(k.stables.change_pct, 'vs 30 days ago')],
    ];
    $('#kpis').innerHTML = cards.map(([t, v, s]) => `<div class="kpi"><h2>${t}</h2><div class="v">${v}</div>${s}</div>`).join('');
    $('#through').textContent = m.last_complete_day;
  }
  function health(h) {
    const el = $('#health');
    if (!h) { el.textContent = 'Health unknown'; return; }
    if (h.status === 'ok') { el.className = 'pill ' + (h.warnings ? 'warn' : 'ok'); el.textContent = h.warnings ? `Checks passed, ${h.warnings} notes` : 'All checks passed'; }
    else { el.className = 'pill bad'; el.textContent = 'Last refresh failed, showing last good data'; }
    el.title = `Checked ${h.checked_at} UTC. Last success ${h.last_success || 'never'} UTC.`;
  }
  function checksTable(v) {
    const rows = v.checks.map(c => {
      const d = c.max_diff_pct != null ? c.max_diff_pct.toFixed(3) + '%' : c.diff_pct != null ? c.diff_pct.toFixed(3) + '%' : '';
      return [`<span class="st ${c.status}">${c.status.toUpperCase()}</span>`, esc(c.name), d, c.tolerance_pct != null ? c.tolerance_pct + '%' : ''];
    });
    $('#checks').innerHTML = `<div class="card chk">` + table(`Validation report for ${v.last_complete_day} (${v.summary.pass} passed, ${v.summary.warn} notes, ${v.summary.fail} failed)`,
      ['Status', 'Check', 'Largest difference', 'Tolerance'], rows,
      'FAIL blocks publishing. WARN is informational (a known definition gap or a check that compares one provider with itself). Full details: data/validation.json.').replace('<div class="card">', '<div>') + '</div>';
  }

  // ------------------------------------------------------------------ controls
  function seg(id, key, parse) {
    const g = $('#' + id);
    const sync = () => g.querySelectorAll('button').forEach(b => b.setAttribute('aria-checked', String(parse(b.dataset.v) === S[key])));
    g.addEventListener('click', e => { const b = e.target.closest('button'); if (!b) return; S[key] = parse(b.dataset.v); sync(); save(); renderAll(); });
    g.addEventListener('keydown', e => {
      if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
      const bs = [...g.querySelectorAll('button')], i = bs.indexOf(document.activeElement);
      const n = bs[(i + (e.key === 'ArrowRight' ? 1 : bs.length - 1)) % bs.length]; n.focus(); n.click();
    });
    sync();
  }
  function save() { try { localStorage.setItem('am-view', JSON.stringify(S)); } catch (e) { /* private mode */ } }
  function restore() { try { Object.assign(S, JSON.parse(localStorage.getItem('am-view') || '{}')); } catch (e) { /* ignore */ } }

  function theme() {
    const btn = $('#theme');
    const cur = () => document.documentElement.dataset.theme || (matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark');
    const label = () => btn.setAttribute('aria-label', cur() === 'dark' ? 'Switch to light theme' : 'Switch to dark theme');
    btn.addEventListener('click', () => {
      const t = cur() === 'dark' ? 'light' : 'dark';
      document.documentElement.dataset.theme = t;
      try { localStorage.setItem('theme', t); } catch (e) { /* ignore */ }
      label(); renderAll();
    });
    label();
  }

  function init() {
    restore();
    if (Q.has('grain')) S.grain = Q.get('grain') === 'w' ? 'w' : 'd';
    if (Q.has('range')) S.range = Number(Q.get('range')) || 0;
    seg('range', 'range', Number); seg('grain', 'grain', String);
    const mk = $('#markers'); mk.checked = S.markers; mk.addEventListener('change', () => { S.markers = mk.checked; save(); renderAll(); });
    theme();
    Promise.all([load('meta'), load('kpis')]).then(kpis).catch(e => { $('#kpis').innerHTML = `<p class="err">Could not load data: ${e.message}</p>`; });
    fetch('data/health.json', { cache: 'no-cache' }).then(r => r.ok ? r.json() : null).then(health).catch(() => health(null));
    document.querySelectorAll('section.sec[data-files]').forEach(initSection);
    const io = new IntersectionObserver(es => { if (es.some(e => e.isIntersecting)) { load('validation').then(checksTable); io.disconnect(); } }, { rootMargin: '300px 0px' });
    io.observe($('#method'));
    let rt; window.addEventListener('resize', () => { clearTimeout(rt); rt = setTimeout(() => { for (const r of charts.values()) if (r.u) r.u.setSize({ width: r.plotEl.clientWidth, height: window.innerWidth < 560 ? 210 : 240 }); }, 150); });
    const links = [...document.querySelectorAll('.nav a')];
    const so = new IntersectionObserver(es => es.forEach(e => { if (e.isIntersecting) links.forEach(a => a.toggleAttribute('aria-current', a.getAttribute('href') === '#' + e.target.id)); }), { rootMargin: '-40% 0px -55% 0px' });
    document.querySelectorAll('main section[id]').forEach(s => so.observe(s));
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
