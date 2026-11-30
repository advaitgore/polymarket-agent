# Polymarket Trading Agent

A fully automated system that turns Polymarket probability moves into simulated
equity/ETF paper trades, using real Yahoo Finance prices. No broker, no
credentials, no real money.

## Current status (Nov 2026)

**The bot now trades crypto only, with the 28-day trend.** Seven months of paper
trading (Apr-Nov 2026, +10.9% on 51 closed trades at the time of the review)
were followed by a full statistical review. The review changed the strategy:

- **New entries are crypto only** (IBIT / ETHA / MSTR). All other themes are in
  `PAUSED_THEMES`: signals are still logged, but no new positions open.
- **28-day trend filter.** A crypto trade is only taken in the direction of the
  coin's 28-day trend: longs when BTC/ETH is above its level 28 days ago, shorts
  when below. Fails closed if price data is missing.
- **Exit D for crypto.** No take-profit, no resolution exit. The position rides
  the trend under the trailing stop, closes with `TREND_EXIT` when the 28-day
  trend flips against it, and has a 20-trading-day cap.
- **Two direction-mapping bugs fixed** ("blockade ... lifted" and "no rate cuts"
  markets were mapped to the wrong side).

The live test runs until about February 2027. Pass rule, set in advance: crypto
P&L positive since the change, worst drawdown under $60.

## What the research found

Every test below used pass/fail rules set before running, Newey-West or
clustered standard errors, and the bot's own logged signals and trades.

**The money was real, but it came from crypto momentum, not from Polymarket.**

- Over the whole run: +10.9%, 53% win rate, per-trade t = 0.91. Not enough to
  rule out luck. After the August logic change the result was t = 0.29.
- 76% of crypto signals simply agreed with the coin's own last-24h move.
  Controlling for that move, the Polymarket signal adds nothing (t = -0.55).
- Running the bot's own rules on BTC with no Polymarket input reproduces the
  2026 result (+10.3% vs +10.9%), but loses money in 2021, 2022, 2024 and 2025.

**Other themes show no edge.**

- Defense signals were *anti*-predictive (NOC sell on rising ceasefire odds:
  21% hit rate, t = -4.5).
- Fed -> TLT, politics -> SPY and Hormuz -> XLE show no predictive power once
  the asset's own price move is controlled for. The XLE "edge" was a mapping bug.
- Weekend/overnight gaps: Polymarket moves while stocks are closed do predict
  the opening gap (XLE weekend gap +0.85%, 83% hit), but the information is
  fully priced at the open. There is nothing left to trade after 09:30.

**What does survive is multi-week crypto trend-following.**

- Long/short BTC on a 14-50 day trend works in both 2015-2020 and 2021-2026
  (28-day lookback, 2021-26: Sharpe 0.80). 1-10 day trends fail since 2021.
- On the live trades: 9 crypto trades *with* the 28-day trend made +$67.8
  (78% winners); 10 *against* it made +$0.8. The losses after the October peak
  were buys against a falling trend.
- Exit comparison on BTC 2021-2026 (same entries): the old exit (2R take-profit,
  5-day cap) made +31%, Sharpe 0.35. Exit D made +93%, Sharpe 0.72, and was the
  only exit family that produced 3R+ winners. It also held up at higher costs.

**Things that did not help:**

- Walk-forward ML (logistic, small neural net, gradient boosting): every model
  overfit (neural net 90% in-sample, 51% out-of-sample). None beat "follow
  momentum".
- Faster or blended trend filters to catch reversals earlier (14-day, blends,
  overrides) did worse. Winning and losing reversal trades look identical at
  entry.
- Tweaking stops on the old strategy: stops cut real losers (only 1 of 8
  stop-outs would have recovered).

**Trade-offs of the new setup, stated plainly:**

- It is late at turning points and gives up early-reversal winners (e.g. the
  Aug 17 IBIT buy, +$39).
- Expect a win rate near 40%: more small losses, with profit coming from a few
  long trend rides.
- Fewer trades: one crypto position at a time, held up to 20 trading days.
- Applied to the live history it would have made *less* overall (+$67.8 vs
  +$108.8), because pausing other themes also removed some winners. Its benefit
  is a much smaller drawdown (about -$10 vs -$83), not higher past profit.
- The backtest suggests roughly S&P-like returns with smaller drops at 2% risk.
  Beating the market is not proven.

## Architecture

```
polymarket-agent/
|-- pipeline/     # Python backend: signal detection, scoring, trade execution
|-- dashboard/    # React + Express web dashboard
```

## Pipeline (`pipeline/`)

Runs one single-shot cycle every 15 minutes during US market hours on
weekdays, re-invoked by a systemd timer on the VPS:

1. **Fetch** - pulls active Polymarket markets via the public Gamma API (no auth).
2. **Detect** - scores 24h probability moves, classifies by theme, computes an
   instrument-quality-adjusted edge score.
3. **Trade** - selects the best eligible signal, sizes it against real Yahoo
   Finance prices, applies gates, and opens a simulated position.
4. **Mark** - marks open positions to live prices; runs resolution-exit,
   trailing-stop, trend-exit and close-trigger logic every cycle.
5. **Adapt** - daily, adjusts theme->ticker weights from realized P&L and prunes
   stale weight keys.

(A news-verification step exists in the codebase but is disabled;
`NEWS_CHECK_ENABLED = False`.)

### Edge score and instrument quality

```
raw_edge  = (|prob_change_pp| / 5) * recency * confidence
quality   = 0.4 * correlation_quality(theme) + 0.6 * max(0.1, theme_win_rate)
edge      = raw_edge * quality
```

`correlation_quality` is a per-theme static prior in `correlations.json`;
`theme_win_rate` is the rolling win rate from closed trades. Signals whose
adjusted edge falls below `MIN_EDGE_SCORE` (currently 1.0) are not
trade-eligible. Per-theme gates apply a higher bar to the beta themes.

The research found the edge score does **not** predict trade P&L (correlation
about 0). It is kept as a noise filter and a tiebreaker between signals, not as
a measure of expected profit.

### Themes -> Instruments

| Theme | Primary | Universe | New entries | Max hold (trading days) |
|---|---|---|---|---|
| `crypto_major` | IBIT | ETHA, MSTR | **active** (28-day trend filter) | 20 |
| `defense_geopolitics` | LMT | NOC, RTX, ITA, GD, PLTR | paused | 12 |
| `tech_ai` | QQQ | NVDA, MSFT, AAPL, GOOGL, META, AMZN, TSLA | paused | 6 |
| `us_politics_macro` | SPY | QQQ, XLF, XLI, IWM | paused | 8 |
| `global_macro` | TLT | IEF, SPY, QQQ, XLF, GLD | paused | 7 |
| `energy_geopolitics` | XLE | XOP, USO, XOM, CVX | paused | 7 |

Paused themes are still detected, scored and logged to `signals.csv`, so they
can be re-tested later. Any open position in a paused theme still exits
normally.

### Entry gates (in `select_best_signal`)

- **Neutral-sentiment skip** - ambiguous direction is not traded.
- **Paused themes** - no new entries for themes in `PAUSED_THEMES`.
- **Crypto 28-day trend filter** - crypto longs only when the underlying coin
  (BTC-USD / ETH-USD) is above its close 28 days ago, shorts only when below
  (`CRYPTO_TREND_FILTER_ENABLED`, `CRYPTO_TREND_LOOKBACK_DAYS`).
- **energy_geopolitics gate** - blocks `case_by_case` direction; requires edge
  >= 4.5 (relaxes to 3.5 once rolling win rate > 40%).
- **global_macro gate** - requires edge >= 3.5 (relaxes to 2.5 once win rate
  > 45%).
- **Factor-bucket cap** - at most one open position per bucket
  (equity_index, energy, defense, crypto, tech_single, rates).
- **Cooldowns** - per market-side and per symbol re-entry (24h).
- **Realized-vol gate** - blocks/derisks when 1d/30d vol ratio is elevated.
- **MIN_EDGE_SCORE floor** - universal post-quality-adjustment floor (1.0).

### Exit logic (in `update_mark_prices` / `_check_close_triggers`)

Priority order per cycle:

1. **RESOLUTION_EXIT** - if the triggering Polymarket market has effectively
   resolved (max outcome probability >= 0.85 or <= 0.15), close immediately.
   Skipped for crypto (`RESOLUTION_EXIT_SKIP_THEMES`): a crypto trade follows
   the coin's trend, not a single market.
2. **Trailing stop / breakeven** - once a position reaches 50% of its 2R
   distance the stop ratchets to breakeven; past 75% it trails at 40% of that
   distance behind the mark. The stop never widens.
3. **SL_HIT / TP_HIT** - stop-loss or take-profit touched. Crypto has no
   take-profit (`THEMES_WITHOUT_TP`).
4. **TREND_EXIT** - crypto only: close when the 28-day trend flips against the
   position (`CRYPTO_TREND_EXIT_ENABLED`).
5. **TIME_EXIT** - theme max hold reached (see table above).

### Risk management

- **Account equity:** $1,000 virtual
- **Risk per trade:** ~2% of equity (`RISK_PCT`), scaled down in elevated vol
- **Max open positions:** 10
- **Min risk/reward:** 2:1 (`RR_MIN`)
- **Stops:** ATR-based (14d, 1.5x), floored at 5% of entry (`ATR_MIN_STOP_FRACTION`)
- **Simulated fills only** - no broker connectivity

### Key files

| File | Purpose |
|---|---|
| `main.py` | Single-shot pipeline cycle |
| `run_hour.py` | Hourly driver for external schedulers |
| `watchdog.py` | Always-on wrapper that restarts the pipeline if it dies |
| `fetch_markets.py` | Polymarket Gamma API fetcher |
| `detect_signals.py` | Theme classification, edge + instrument-quality scoring |
| `trade_executor.py` | Sizing, gates, exits, Yahoo Finance prices |
| `adaptive_mapper.py` | Daily theme-weight updates + stale-key pruning |
| `config.py` | All tunable parameters |
| `correlations.json` | Theme mappings, correlation_quality, blocklist |
| `correlations_weights.json` | Adaptive theme->ticker weights (managed) |
| `data/signals.csv` | Full signal feed |
| `data/trades.csv` | Simulated trade log |

### Running the pipeline

```bash
cd pipeline
pip install requests pandas
python main.py        # one cycle
python watchdog.py    # always-on local worker
```

`run_hour.py` is a short-lived hourly driver for Task Scheduler / cron.

## Dashboard (`dashboard/`)

React + Express web app that reads `signals.csv` and `trades.csv` in real time:
Live Markets, Signals (with theme badges + tradability filter), Trades
(open/closed with real stock P&L), and Performance (theme breakdown, equity
curve).

```bash
cd dashboard
npm install
npm run dev                       # development
npm run build                     # production build
NODE_ENV=production node dist/index.cjs
```

## Data files

- `data/signals.csv` and `data/trades.csv` are generated on the host.
- `data/markets.db` (SQLite) is excluded from the repo and regenerated on first run.

## No external secrets required

- Polymarket: public Gamma API, no key
- Stock prices: Yahoo Finance public API, no key
- No broker, no trading credentials

## Honest limitations

- **Polymarket is not the source of the edge.** On liquid ETFs, Polymarket moves
  add nothing beyond the asset's own momentum. The bot is effectively a crypto
  trend-follower that uses Polymarket signals as entry triggers.
- **The live sample is small.** 51 closed trades at t = 0.91 cannot rule out
  luck, and the new rules have only just gone live.
- **The fixes were designed after seeing 2026's losses.** Testing them on
  2015-2020 and 2021-2026 reduces the risk of fitting to one year but does not
  remove it.
- **Simulated fills only.** No slippage, borrow fees, FX conversion or taxes are
  modeled. Live trading would need a broker integration (e.g. the IBKR API) and
  a margin account to short; registered Canadian accounts (TFSA/RRSP) cannot
  short.
- **Not financial advice.** This is a research and paper-trading project.
