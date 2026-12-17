/**
 * Read-only views over the pipeline's files that the redesigned dashboard needs:
 * bot config, enriched trades, account overview, the 28-day crypto trend, and recent
 * bot activity parsed from the log. Nothing here writes to the pipeline.
 */
import type { Express } from "express";
import fs from "fs";
import path from "path";
import { parse } from "csv-parse/sync";

const PIPELINE_DIR = process.env.PIPELINE_DIR || path.resolve(process.cwd(), "..", "pipeline");
const CONFIG_PY = path.resolve(PIPELINE_DIR, "config.py");
const TRADES_CSV = path.resolve(PIPELINE_DIR, "data", "trades.csv");
const LOG_FILE = path.resolve(PIPELINE_DIR, "logs", "system.log");

// ── Bot config (parsed from config.py so the dashboard never disagrees with the bot) ──
export type BotConfig = {
  account_base: number;
  paused_themes: string[];
  themes_without_tp: string[];
  max_hold_days: Record<string, number>;
  trend_lookback_days: number;
  trend_underlying: Record<string, string>;
};

function setLiteral(src: string, name: string): string[] {
  const m = src.match(new RegExp(`^${name}\\s*=\\s*\\{([\\s\\S]*?)\\}`, "m"));
  if (!m) return [];
  return Array.from(m[1].replace(/#.*$/gm, "").matchAll(/"([^"]+)"/g)).map(x => x[1]);
}

let configCache: { at: number; cfg: BotConfig } | null = null;
export function botConfig(): BotConfig {
  if (configCache && Date.now() - configCache.at < 60_000) return configCache.cfg;
  const src = fs.existsSync(CONFIG_PY) ? fs.readFileSync(CONFIG_PY, "utf-8") : "";
  const num = (name: string, dflt: number) => {
    const m = src.match(new RegExp(`^${name}\\s*=\\s*([\\d_.]+)`, "m"));
    return m ? parseFloat(m[1].replace(/_/g, "")) : dflt;
  };
  const maxHold: Record<string, number> = {};
  const mh = src.match(/^THEME_MAX_HOLD_TRADING_DAYS\s*=\s*\{([\s\S]*?)\}/m);
  if (mh) for (const x of Array.from(mh[1].replace(/#.*$/gm, "").matchAll(/"([^"]+)"\s*:\s*(\d+)/g))) maxHold[x[1]] = parseInt(x[2]);
  const und: Record<string, string> = {};
  const cu = src.match(/^CRYPTO_TREND_UNDERLYING\s*=\s*\{([\s\S]*?)\}/m);
  if (cu) for (const x of Array.from(cu[1].matchAll(/"([^"]+)"\s*:\s*"([^"]+)"/g))) und[x[1]] = x[2];
  const cfg: BotConfig = {
    account_base: num("ACCOUNT_EQUITY_USD", 1000),
    paused_themes: setLiteral(src, "PAUSED_THEMES"),
    themes_without_tp: setLiteral(src, "THEMES_WITHOUT_TP"),
    max_hold_days: maxHold,
    trend_lookback_days: num("CRYPTO_TREND_LOOKBACK_DAYS", 28),
    trend_underlying: Object.keys(und).length ? und : { IBIT: "BTC-USD", ETHA: "ETH-USD", MSTR: "BTC-USD" },
  };
  configCache = { at: Date.now(), cfg };
  return cfg;
}

// ── Trades ──────────────────────────────────────────────────────────────────
export type RichTrade = {
  trade_id: string; signal_id: string; symbol: string; side: "BUY" | "SELL"; theme: string; status: "OPEN" | "CLOSED";
  market_name: string; quantity: number; entry_price: number; mark_price: number;
  stop_loss: number | null; take_profit: number | null; uses_take_profit: boolean;
  open_date: string; close_date: string; close_reason: string;
  pnl: number; initial_risk: number | null; r_multiple: number | null;
  locked_pnl: number | null; days_held: number; max_hold_days: number | null;
};

const num = (v: any): number | null => { const n = parseFloat(v); return Number.isFinite(n) ? n : null; };

/** Weekdays strictly after the open date, up to and including the end date (ET calendar). */
export function tradingDaysBetween(openIso: string, endIso?: string): number {
  const toEtDate = (d: Date) => new Date(d.toLocaleString("en-US", { timeZone: "America/New_York" }));
  const a = toEtDate(new Date(openIso)); a.setHours(0, 0, 0, 0);
  const b = toEtDate(endIso ? new Date(endIso) : new Date()); b.setHours(0, 0, 0, 0);
  let n = 0;
  for (const d = new Date(a); d < b;) {
    d.setDate(d.getDate() + 1);
    const wd = d.getDay();
    if (wd !== 0 && wd !== 6) n++;
  }
  return n;
}

export function readTrades(): RichTrade[] {
  if (!fs.existsSync(TRADES_CSV)) return [];
  let rows: any[] = [];
  try { rows = parse(fs.readFileSync(TRADES_CSV, "utf-8"), { columns: true, skip_empty_lines: true, relax_column_count: true }); }
  catch { return []; }
  const cfg = botConfig();
  return rows.map(r => {
    const side = String(r.side).toUpperCase() === "BUY" ? "BUY" : "SELL";
    const sign = side === "BUY" ? 1 : -1;
    const status = String(r.status).toUpperCase() === "OPEN" ? "OPEN" : "CLOSED";
    const qty = num(r.quantity) ?? 0, entry = num(r.entry_price) ?? 0, mark = num(r.mark_price) ?? entry;
    const tp = num(r.take_profit), sl = num(r.stop_loss);
    const theme = (r.theme || "unclassified").trim();
    // trades.csv stop_loss is the trailed stop, so the initial risk comes from the 2R take-profit distance.
    const risk = tp !== null && qty > 0 ? qty * Math.abs(tp - entry) / 2 : null;
    const pnl = status === "OPEN" ? (num(r.unrealized_pnl) ?? (mark - entry) * sign * qty) : (num(r.realized_pnl) ?? 0);
    const locked = status === "OPEN" && sl !== null ? (sl - entry) * sign * qty : null;
    return {
      trade_id: r.trade_id || "", signal_id: r.signal_id || "", symbol: r.symbol, side, theme, status,
      market_name: r.market_name || "", quantity: qty, entry_price: entry, mark_price: mark,
      stop_loss: sl, take_profit: tp, uses_take_profit: !cfg.themes_without_tp.includes(theme),
      open_date: r.open_date || r.timestamp || "", close_date: r.close_date || "", close_reason: r.close_reason || "",
      pnl, initial_risk: risk, r_multiple: risk ? pnl / risk : null, locked_pnl: locked,
      days_held: tradingDaysBetween(r.open_date || r.timestamp, status === "CLOSED" ? r.close_date : undefined),
      max_hold_days: cfg.max_hold_days[theme] ?? null,
    } as RichTrade;
  }).sort((a, b) => b.open_date.localeCompare(a.open_date));
}

// ── Log tail ────────────────────────────────────────────────────────────────
function tailLog(bytes: number): string[] {
  if (!fs.existsSync(LOG_FILE)) return [];
  const size = fs.statSync(LOG_FILE).size;
  const start = Math.max(0, size - bytes);
  const fd = fs.openSync(LOG_FILE, "r");
  try {
    const buf = Buffer.alloc(size - start);
    fs.readSync(fd, buf, 0, buf.length, start);
    const lines = buf.toString("utf-8").split("\n");
    if (start > 0) lines.shift();
    return lines;
  } finally { fs.closeSync(fd); }
}

const LINE = /^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \[\w+\] (\w+): (.*)$/;
const utc = (s: string) => s.replace(" ", "T") + "Z";

// ── Schedule ────────────────────────────────────────────────────────────────
function etParts(d: Date) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York", weekday: "short", hour: "2-digit", minute: "2-digit", hour12: false,
  }).formatToParts(d).map(x => [x.type, x.value]));
  return { wd: p.weekday as string, mins: (parseInt(p.hour) % 24) * 60 + parseInt(p.minute) };
}
function inRunWindow(d = new Date()) {
  const { wd, mins } = etParts(d);
  return !["Sat", "Sun"].includes(wd) && mins >= 9 * 60 + 30 && mins < 16 * 60;
}
function nextRunStart(d = new Date()): string {
  const q = 15 * 60_000;
  const first = Math.ceil(d.getTime() / q) * q; // runs start on quarter-hours (09:30 ET)
  for (let i = 0; i < 8 * 24 * 4; i++) {
    const t = new Date(first + i * q);
    if (inRunWindow(t)) return t.toISOString();
  }
  return "";
}

// ── Trend (same rule as trade_executor.crypto_trend_sign) ────────────────────
type TrendInfo = {
  symbol: string; underlying: string; direction: "up" | "down" | "unknown";
  price: number | null; last_close: number | null; last_close_date: string | null;
  reference: number | null; reference_date: string | null; change_pct: number | null;
  next_reference: number | null; week_references: number[];
  history: { date: string; close: number }[];
};
let trendCache: { at: number; data: TrendInfo[] } | null = null;

async function fetchDaily(sym: string) {
  const u = `https://query1.finance.yahoo.com/v8/finance/chart/${encodeURIComponent(sym)}?interval=1d&range=6mo`;
  const r = await fetch(u, { headers: { "User-Agent": "Mozilla/5.0" } });
  if (!r.ok) throw new Error(`Yahoo ${r.status}`);
  const j: any = await r.json();
  const res = j.chart.result[0];
  const closes: number[] = res.indicators.quote[0].close;
  const out: { date: string; close: number }[] = [];
  res.timestamp.forEach((t: number, i: number) => {
    if (closes[i] != null) out.push({ date: new Date(t * 1000).toISOString().slice(0, 10), close: closes[i] });
  });
  const dedup = new Map(out.map(x => [x.date, x]));
  return { points: Array.from(dedup.values()), price: res.meta?.regularMarketPrice ?? null };
}

async function trends(): Promise<TrendInfo[]> {
  if (trendCache && Date.now() - trendCache.at < 15 * 60_000) return trendCache.data;
  const cfg = botConfig();
  const L = cfg.trend_lookback_days;
  const pairs = [["IBIT", cfg.trend_underlying.IBIT || "BTC-USD"], ["ETHA", cfg.trend_underlying.ETHA || "ETH-USD"]];
  const data: TrendInfo[] = [];
  for (const [symbol, underlying] of pairs) {
    try {
      const { points, price } = await fetchDaily(underlying);
      const nf = [...points].reverse(); // newest first, [0] is today's partial bar
      const ok = nf.length >= L + 2;
      const last = ok ? nf[1] : null, base = ok ? nf[1 + L] : null;
      const dir = last && base && last.close !== base.close ? (last.close > base.close ? "up" : "down") : "unknown";
      data.push({
        symbol, underlying, direction: dir, price: price ?? nf[0]?.close ?? null,
        last_close: last?.close ?? null, last_close_date: last?.date ?? null,
        reference: base?.close ?? null, reference_date: base?.date ?? null,
        change_pct: last && base ? (last.close / base.close - 1) * 100 : null,
        next_reference: nf[L]?.close ?? null,
        week_references: nf.slice(L - 6, L + 1).map(x => x.close).reverse(),
        history: points.slice(-90),
      });
    } catch {
      data.push({ symbol, underlying, direction: "unknown", price: null, last_close: null, last_close_date: null,
        reference: null, reference_date: null, change_pct: null, next_reference: null, week_references: [], history: [] });
    }
  }
  trendCache = { at: Date.now(), data };
  return data;
}

// ── Activity ────────────────────────────────────────────────────────────────
type Activity = { time: string; kind: "opened" | "closed" | "stop" | "skip"; symbol: string; text: string; detail?: string; count?: number; pnl?: number };

const SKIP_WORDS: [RegExp, string][] = [
  [/against (\d+)d trend \((up|down)\)/, "against the $1-day trend ($2)"],
  [/factor bucket '(\w+)' already occupied/, "a $1 position is already open"],
  [/theme '(\w+)' paused/, "theme paused"],
  [/symbol cooldown active/, "cooling down after a recent trade"],
  [/market already resolved/, "market already resolved"],
  [/no \d+d trend data/, "trend data unavailable"],
  [/gate/, "below the theme's signal threshold"],
];

function activity(): { events: Activity[]; last_cycle: string | null } {
  const lines = tailLog(6_000_000);
  const events: Activity[] = [];
  const skipKey = new Map<string, Activity>();
  const stopKey = new Map<string, Activity>();
  let lastCycle: string | null = null;
  for (const ln of lines) {
    const m = ln.match(LINE);
    if (!m) continue;
    const [, ts, mod, msg] = m;
    const time = utc(ts);
    if (mod === "main" && /^CYCLE \d+/.test(msg)) { lastCycle = time; continue; }
    if (mod !== "trade_executor") continue;
    let x: RegExpMatchArray | null;
    if ((x = msg.match(/^Simulated trade only.*?: (BUY|SELL) ([\d.]+)× (\w+) @ \$([\d.]+).*?SL=\$([\d.]+).*?risk=\$([\d.]+).*?signal=(.*?)\]?$/))) {
      events.push({ time, kind: "opened", symbol: x[3], text: `${x[1] === "BUY" ? "Bought" : "Shorted"} ${x[3]} at $${x[4]}`,
        detail: `Risking $${x[6]}, stop $${x[5]}. Signal: ${x[7]}` });
    } else if ((x = msg.match(/^Position CLOSED \[(\w+)\] (BUY|SELL) [\d.]+× (\w+) \| entry=\$([\d.]+) exit=\$([\d.]+) realized_pnl=\$(-?[\d.]+)/))) {
      events.push({ time, kind: "closed", symbol: x[3], pnl: parseFloat(x[6]),
        text: `Closed ${x[3]} ${x[2] === "BUY" ? "long" : "short"}: ${exitWords(x[1])}`, detail: `Entry $${x[4]}, exit $${x[5]}` });
    } else if ((x = msg.match(/^Trail stop adjusted (\w+) \[(\w+)\]: SL ([\d.]+) -> ([\d.]+)/))) {
      const key = `${ts.slice(0, 10)}|${x[2]}`;
      const ev = stopKey.get(key);
      if (ev) { ev.count = (ev.count || 1) + 1; ev.time = time; ev.text = `Moved ${x[1]} stop to $${x[4]}`; }
      else {
        const e: Activity = { time, kind: "stop", symbol: x[1], text: `Moved ${x[1]} stop to $${x[4]}`, detail: `from $${x[3]}`, count: 1 };
        stopKey.set(key, e); events.push(e);
      }
    } else if ((x = msg.match(/^Skip (\w+) \[(BUY|SELL)\]: (.*)$/))) {
      if (/outcome sentiment neutral/.test(x[3])) continue;
      let why = x[3];
      for (const [re, w] of SKIP_WORDS) if (re.test(x[3])) { why = x[3].replace(new RegExp(`.*${re.source}.*`), w); break; }
      const key = `${ts.slice(0, 10)}|${x[1]}|${x[2]}|${why}`;
      const ev = skipKey.get(key);
      if (ev) { ev.count = (ev.count || 1) + 1; ev.time = time; }
      else {
        const e: Activity = { time, kind: "skip", symbol: x[1], text: `Skipped ${x[2] === "BUY" ? "a buy" : "a short"} on ${x[1]}`, detail: why, count: 1 };
        skipKey.set(key, e); events.push(e);
      }
    }
  }
  events.sort((a, b) => b.time.localeCompare(a.time));
  return { events: events.slice(0, 40), last_cycle: lastCycle };
}

export function exitWords(reason: string): string {
  return ({
    TREND_EXIT: "trend flipped", SL_HIT: "stop hit", TRAIL_STOP: "trailing stop (profit locked)", TP_HIT: "take-profit hit",
    TIME_EXIT: "time limit reached", RESOLUTION_EXIT: "market resolved",
  } as Record<string, string>)[reason] || reason.toLowerCase().replace(/_/g, " ");
}

// ── Overview ────────────────────────────────────────────────────────────────
function overview() {
  const cfg = botConfig();
  const trades = readTrades();
  const closed = trades.filter(t => t.status === "CLOSED").sort((a, b) => a.close_date.localeCompare(b.close_date));
  const open = trades.filter(t => t.status === "OPEN");
  const realized = closed.reduce((s, t) => s + t.pnl, 0);
  const unrealized = open.reduce((s, t) => s + t.pnl, 0);
  const base = cfg.account_base;

  const curve: { date: string; equity: number; realized: number }[] = [];
  const first = trades.length ? trades.map(t => t.open_date).sort()[0] : new Date().toISOString();
  curve.push({ date: first, equity: base, realized: base });
  let cum = base;
  for (const t of closed) { cum += t.pnl; curve.push({ date: t.close_date, equity: cum, realized: cum }); }
  curve.push({ date: new Date().toISOString(), equity: cum + unrealized, realized: cum });
  let peak = -Infinity, maxDd = 0, maxDdPct = 0;
  const withDd = curve.map(p => {
    peak = Math.max(peak, p.equity);
    const dd = p.equity - peak;
    if (dd < maxDd) { maxDd = dd; maxDdPct = dd / peak * 100; }
    return { ...p, drawdown: dd };
  });

  const wins = closed.filter(t => t.pnl > 0), losses = closed.filter(t => t.pnl < 0);
  const gw = wins.reduce((s, t) => s + t.pnl, 0), gl = -losses.reduce((s, t) => s + t.pnl, 0);
  const group = (key: (t: RichTrade) => string) => {
    const m: Record<string, { key: string; trades: number; wins: number; pnl: number; open: number }> = {};
    for (const t of trades) {
      const k = key(t);
      m[k] ||= { key: k, trades: 0, wins: 0, pnl: 0, open: 0 };
      if (t.status === "OPEN") { m[k].open++; continue; }
      m[k].trades++; m[k].pnl += t.pnl; if (t.pnl > 0) m[k].wins++;
    }
    return Object.values(m).sort((a, b) => b.pnl - a.pnl);
  };
  const act = activity();
  return {
    account_base: base, equity: base + realized + unrealized, realized, unrealized,
    return_pct: (realized + unrealized) / base * 100, started: first,
    max_drawdown: maxDd, max_drawdown_pct: maxDdPct, curve: withDd,
    stats: {
      closed: closed.length, wins: wins.length, losses: losses.length,
      win_rate: closed.length ? wins.length / closed.length * 100 : null,
      avg_win: wins.length ? gw / wins.length : null, avg_loss: losses.length ? -gl / losses.length : null,
      profit_factor: gl > 0 ? gw / gl : null,
      best: closed.length ? Math.max(...closed.map(t => t.pnl)) : null,
      worst: closed.length ? Math.min(...closed.map(t => t.pnl)) : null,
    },
    by_theme: group(t => t.theme).map(g => ({ ...g, paused: cfg.paused_themes.includes(g.key) })),
    by_exit: group(t => t.close_reason || "OPEN").filter(g => g.key !== "OPEN").map(g => ({ ...g, label: exitWords(g.key) })),
    bot: { running_window: inRunWindow(), last_run: act.last_cycle, next_run: inRunWindow() ? null : nextRunStart() },
    config: cfg,
  };
}

export function registerInsightRoutes(app: Express) {
  app.get("/api/bot-config", (_req, res) => res.json(botConfig()));
  app.get("/api/rich-trades", (_req, res) => res.json(readTrades()));
  app.get("/api/overview", (_req, res) => res.json(overview()));
  app.get("/api/activity", (_req, res) => res.json(activity()));
  app.get("/api/trend", async (_req, res) => {
    try { res.json(await trends()); } catch (e: any) { res.status(502).json({ error: String(e?.message || e) }); }
  });
}
