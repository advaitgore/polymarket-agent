# Dashboard redesign (2026-12-05)

## Why
The bot changed: it now trades crypto only, follows the 28-day trend, and uses exit D
(no take-profit, a trailing stop, an exit when the trend flips, a 20-day cap). The dashboard
still presents the old bot. It opens on a list of unrelated political markets, shows a
take-profit that no longer applies, shows the locked-in stop in red, leads with an "edge
score" that the research found does not predict profit, and never shows the 28-day trend.
The owner wants the important information to be clear, and the whole thing to look better.

## Goals
- Open on an Overview tab that answers, at a glance: how is the account doing, what is the
  open trade doing (profit, locked-in profit, days left), what is the BTC/ETH trend and how
  far price is from flipping it, and what the bot did recently (traded, skipped and why).
- Trades: one clean table with theme, days held, result in $ and in R, plain-English exit
  reasons, no take-profit shown for crypto trades, correct `−$` formatting, nothing dimmed.
- Performance: an equity curve that includes the open trade, drawdown, key stats, P&L by
  theme marked active or paused, P&L by exit reason. The bot log, collapsed.
- Signals: each market shown once (not Yes and No twice), marked with what happened to
  it; a second view for the markets being watched.
- One consistent visual style.

## Non-goals
- No change to the trading bot or its data files.
- Security/auth on the dashboard (owner decision: not now).

## Anti-goals
- Numbers that disagree with the bot (equity, R, days held must match the bot's logic).
- Stats that look meaningful but are not (edge score as a KPI, "unexplained edges", 24h
  counters that read 0 every weekend).

## Approaches considered
- **A. New Overview home + cleanup (chosen by the owner).** Answers the main question on load.
- B. Fix in place, keep the four tabs. Less work; still opens on unrelated markets.
- C. One long page. Simple; the trade history and signal list make it too long.

## Design
Visual plan (builder's call; owner delegated the look):
- Palette: night-navy base `#141A26`, panel `#1B2333`, rules `#2B3547`, text `#E8ECF3`,
  muted `#8D98AD`, gain `#4CC38A`, loss `#F2706B`, locked/stop `#E9B949`.
- Type: IBM Plex Sans everywhere, tabular figures for numbers, sentence-case labels.
- The one bold element: the open-trade "ladder", a horizontal track in units of risk (R)
  showing the original stop, entry, the current stop (with the locked-in zone shaded amber),
  and the current price. Everything else stays quiet.

Server additions (dashboard only, read-only on the pipeline's files):
- `/api/overview`: equity incl. open trade, realized, unrealized, return since start, max
  drawdown, last bot run (from the log), whether the bot is in its run window, next run.
- `/api/trend`: BTC-USD / ETH-USD daily closes from Yahoo, same rule as the bot
  (last complete close vs. the close 28 days earlier), plus the reference price. Cached 15 min.
- `/api/activity`: recent bot events parsed from the tail of `system.log` (trade opened,
  closed, trend exit, stop moved, skips with reasons), collapsed so repeats show as counts.
- `/api/bot-config`: paused themes, themes without take-profit, max hold days, trend
  lookback, parsed from `pipeline/config.py`.

Definitions (match the bot): initial risk R = qty × |take_profit − entry| / 2 (the CSV's
stop_loss is the trailed stop); days held = weekdays after the open date; schedule is
09:30–16:00 ET on weekdays.

Deploy: commit, push, `scripts/deploy.ps1`, then on the VPS `npm run build` in
`dashboard/` and restart `polymarket-dashboard.service` (owner approved on 2026-12-05).
