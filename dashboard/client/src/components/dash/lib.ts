// Shared types and formatting for the dashboard.

export type BotConfig = {
  account_base: number;
  paused_themes: string[];
  themes_without_tp: string[];
  max_hold_days: Record<string, number>;
  trend_lookback_days: number;
};

export type RichTrade = {
  trade_id: string; signal_id: string; symbol: string; side: "BUY" | "SELL"; theme: string; status: "OPEN" | "CLOSED";
  market_name: string; quantity: number; entry_price: number; mark_price: number;
  stop_loss: number | null; take_profit: number | null; uses_take_profit: boolean;
  open_date: string; close_date: string; close_reason: string;
  pnl: number; initial_risk: number | null; r_multiple: number | null;
  locked_pnl: number | null; days_held: number; max_hold_days: number | null;
};

export type Overview = {
  account_base: number; equity: number; realized: number; unrealized: number; return_pct: number;
  started: string; max_drawdown: number; max_drawdown_pct: number;
  curve: { date: string; equity: number; realized: number; drawdown: number }[];
  stats: {
    closed: number; wins: number; losses: number; win_rate: number | null;
    avg_win: number | null; avg_loss: number | null; profit_factor: number | null;
    best: number | null; worst: number | null;
  };
  by_theme: { key: string; trades: number; wins: number; pnl: number; open: number; paused: boolean }[];
  by_exit: { key: string; label: string; trades: number; wins: number; pnl: number }[];
  bot: { running_window: boolean; last_run: string | null; next_run: string | null };
  config: BotConfig;
};

export type Trend = {
  symbol: string; underlying: string; direction: "up" | "down" | "unknown";
  price: number | null; last_close: number | null; last_close_date: string | null;
  reference: number | null; reference_date: string | null; change_pct: number | null;
  next_reference: number | null; week_references: number[];
  history: { date: string; close: number }[];
};

export type ActivityEvent = {
  time: string; kind: "opened" | "closed" | "stop" | "skip";
  symbol: string; text: string; detail?: string; count?: number; pnl?: number;
};

export type Signal = {
  timestamp: string; market_id: string; market_name: string; outcome: string;
  old_prob: number; new_prob: number; change_pp: number;
  correlated_instrument: string; edge_score: number; theme?: string; trade_eligible?: number;
};

const usd0 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const usd2 = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** $1,234.56 / −$11.60 (true minus sign, never "$-11.60"). */
export function money(n: number | null | undefined, opts: { sign?: boolean; whole?: boolean } = {}) {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  const f = (opts.whole ? usd0 : usd2).format(Math.abs(n));
  if (n < 0) return `−${f}`;
  return opts.sign && n > 0 ? `+${f}` : f;
}
export function price(n: number | null | undefined) {
  if (n === null || n === undefined) return "–";
  return n >= 1000 ? usd0.format(n) : usd2.format(n);
}
export function pct(n: number | null | undefined, digits = 1, sign = true) {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  const s = Math.abs(n).toFixed(digits) + "%";
  return n < 0 ? `−${s}` : sign && n > 0 ? `+${s}` : s;
}
export function rMult(n: number | null | undefined) {
  if (n === null || n === undefined || !Number.isFinite(n)) return "–";
  return `${n < 0 ? "−" : n > 0 ? "+" : ""}${Math.abs(n).toFixed(1)}R`;
}
export function tone(n: number | null | undefined) {
  if (!n) return "text-ink-muted";
  return n > 0 ? "text-gain" : "text-loss";
}

const ET = "America/New_York";
export function etDate(iso: string) {
  if (!iso) return "–";
  return new Date(iso).toLocaleDateString("en-US", { timeZone: ET, month: "short", day: "numeric" });
}
export function etDateTime(iso: string) {
  if (!iso) return "–";
  return new Date(iso).toLocaleString("en-US", { timeZone: ET, month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
}
export function etTime(iso: string) {
  return new Date(iso).toLocaleTimeString("en-US", { timeZone: ET, hour: "numeric", minute: "2-digit" });
}
export function ago(iso: string | null) {
  if (!iso) return "never";
  const m = Math.round((Date.now() - new Date(iso).getTime()) / 60000);
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.round(m / 60);
  if (h < 36) return `${h} h ago`;
  return `${Math.round(h / 24)} days ago`;
}

export function themeName(t: string) {
  return ({
    crypto_major: "Crypto", defense_geopolitics: "Defense", energy_geopolitics: "Energy",
    global_macro: "Rates & macro", us_politics_macro: "US politics", tech_ai: "Tech & AI",
  } as Record<string, string>)[t] || t.replace(/_/g, " ");
}
export function exitName(r: string) {
  return ({
    TREND_EXIT: "Trend flipped", SL_HIT: "Stop hit", TRAIL_STOP: "Trailing stop", TP_HIT: "Take-profit",
    TIME_EXIT: "Time limit", RESOLUTION_EXIT: "Market resolved",
  } as Record<string, string>)[r] || r.toLowerCase().replace(/_/g, " ");
}
export function sideName(side: string) { return side === "BUY" ? "Long" : "Short"; }
