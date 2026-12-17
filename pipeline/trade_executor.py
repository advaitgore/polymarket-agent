"""
Simulated trade executor — sandbox-only, no broker connectivity.

Design
------
* Virtual account equity starts at ACCOUNT_EQUITY_USD (default $1 000).
  It grows/shrinks with every realized P&L recorded in trades.csv.

* Price architecture (FIXED):
  - Entry price  = real stock/ETF price from Yahoo Finance (no auth needed)
  - Mark price   = real stock/ETF price from Yahoo Finance (refreshed every cycle)
  - P&L          = (mark_price - entry_price) × quantity  (real dollar gain/loss)
  - Polymarket probability is the SIGNAL source only — never used as a price

* Position sizing
  - Risk dollar = RISK_PCT * current_equity  (default 1% → $10)
  - Stop-loss distance is estimated from stock volatility: DEFAULT_SL_FRACTION
    of entry price (falls back to 5% = 0.05).
  - quantity = risk_dollar / (entry_price * sl_fraction)
    (fractional shares allowed)
  - A trade is only taken if TP distance >= RR_MIN × SL distance (default 2×).

* Exposure cap
  - Total open notional = sum(mark_price * quantity) for all OPEN rows.
  - New trades are skipped if adding the new notional would push total above
    MAX_EXPOSURE_PCT * current_equity  (default 30% → $300).

* Automatic position management (called every cycle during market hours)
  - Each open position is marked to the latest REAL stock price from Yahoo Finance.
  - Close triggers:
      (a) mark_price <= stop_loss   → SL_HIT (TRAIL_STOP if the stop had been
          trailed to breakeven or better)
      (b) mark_price >= take_profit → TP_HIT   (inverted for SELL)
      (c) trading_days_open > MAX_HOLD_TRADING_DAYS → TIME_EXIT
  - On close: update row with realized_pnl, close_date, close_reason, status=CLOSED.

trades.csv canonical columns (see db_init.py):
  trade_id, signal_id, timestamp, symbol, side, quantity,
  entry_price, mark_price, unrealized_pnl,
  stop_loss, take_profit, open_date, close_date, realized_pnl, close_reason,
  market_id, market_name, edge_score,
  execution_venue, broker, status, theme

No IBKR, TWS, IB Gateway, or any external network call is made anywhere
in this module except Yahoo Finance public market data (no auth required).
"""
import logging
import csv
import os
import sqlite3
import uuid
import math
import json
import urllib.request
import urllib.error
import time

from market_calendar import is_trading_day
from datetime import datetime, timezone, timedelta
from typing import Dict, List, Optional, Tuple

import pandas as pd

from config import (
    DB_PATH, TRADES_CSV,
    SIM_EXECUTION_VENUE, SIM_BROKER,
    ACCOUNT_EQUITY_USD, RISK_PCT, RR_MIN,
    MAX_OPEN_POSITIONS, MAX_HOLD_TRADING_DAYS, DEFAULT_SL_FRACTION,
    MARKET_SIGNAL_COOLDOWN_HOURS, SYMBOL_REENTRY_COOLDOWN_HOURS,
    FACTOR_BUCKETS,
    CRYPTO_TREND_FILTER_ENABLED, CRYPTO_TREND_LOOKBACK_DAYS, CRYPTO_TREND_UNDERLYING,
    CRYPTO_TREND_EXIT_ENABLED, THEMES_WITHOUT_TP, RESOLUTION_EXIT_SKIP_THEMES,
    PAUSED_THEMES,
    ATR_LOOKBACK_DAYS, ATR_MULTIPLIER,
    MIN_HOLD_MARKET_HOURS,
    VOL_GATE_ENABLED, VOL_GATE_MULTIPLIER,
    ENERGY_GEO_EDGE_THRESHOLD_DEFAULT, ENERGY_GEO_EDGE_THRESHOLD_RELAXED,
    ENERGY_GEO_WINRATE_RELAX_TRIGGER, ENERGY_GEO_MIN_TRADES_FOR_GATE,
    TRAIL_BREAKEVEN_TRIGGER_PCT, TRAIL_STOP_TRIGGER_PCT, TRAIL_STOP_DISTANCE_PCT,
    GLOBAL_MACRO_EDGE_THRESHOLD_DEFAULT, GLOBAL_MACRO_EDGE_THRESHOLD_RELAXED,
    GLOBAL_MACRO_WINRATE_RELAX_TRIGGER, GLOBAL_MACRO_MIN_TRADES_FOR_GATE,
    RESOLUTION_EXIT_ENABLED, RESOLUTION_EXIT_PROB_HIGH, RESOLUTION_EXIT_PROB_LOW,
    ATR_MIN_STOP_FRACTION,
    THEME_MAX_HOLD_TRADING_DAYS, DEFAULT_MAX_HOLD_TRADING_DAYS,
)

logger = logging.getLogger(__name__)

EXECUTION_VENUE = SIM_EXECUTION_VENUE
BROKER          = SIM_BROKER

# ── Canonical CSV column order ────────────────────────────────────────────────
CSV_COLUMNS = [
    "trade_id", "signal_id", "timestamp", "symbol", "side", "quantity",
    "entry_price", "mark_price", "unrealized_pnl",
    "stop_loss", "take_profit", "open_date", "close_date",
    "realized_pnl", "close_reason",
    "market_id", "market_name", "edge_score",
    "execution_venue", "broker", "status", "theme",
]


def _normalize_trades_df(df: pd.DataFrame) -> tuple[pd.DataFrame, bool]:
    """Bring any legacy trades.csv layout up to the canonical column set."""
    changed = False

    for column in CSV_COLUMNS:
        if column not in df.columns:
            changed = True
            if column == "status":
                df[column] = "OPEN"
            elif column == "execution_venue":
                df[column] = EXECUTION_VENUE
            elif column == "broker":
                df[column] = BROKER
            elif column == "theme":
                df[column] = "unclassified"
            elif column == "open_date" and "timestamp" in df.columns:
                df[column] = df["timestamp"]
            else:
                df[column] = ""

    df = df.reindex(columns=CSV_COLUMNS, fill_value="")

    if "status" in df.columns:
        df["status"] = df["status"].fillna("OPEN").replace("", "OPEN")
    for column, default in (("execution_venue", EXECUTION_VENUE), ("broker", BROKER), ("theme", "unclassified")):
        if column in df.columns:
            df[column] = df[column].fillna(default).replace("", default)

    return df, changed


def _load_trades_df(normalize: bool = True) -> pd.DataFrame:
    if not os.path.exists(TRADES_CSV):
        return pd.DataFrame(columns=CSV_COLUMNS)

    try:
        df = pd.read_csv(TRADES_CSV)
    except Exception as e:
        logger.warning(f"Could not read trades.csv: {e}")
        return pd.DataFrame(columns=CSV_COLUMNS)

    if df.empty:
        return df.reindex(columns=CSV_COLUMNS, fill_value="")

    df, changed = _normalize_trades_df(df)
    if changed and normalize:
        try:
            df.to_csv(TRADES_CSV, index=False)
            logger.warning("Normalized legacy trades.csv schema to include status and canonical columns")
        except Exception as e:
            logger.warning(f"Could not rewrite normalized trades.csv: {e}")

    return df

# ── In-memory stock price cache (refreshed each cycle call) ──────────────────
_PRICE_CACHE: Dict[str, float] = {}
_PRICE_CACHE_TS: Dict[str, float] = {}   # per-symbol timestamps
_PRICE_CACHE_TTL: float = 60.0   # seconds before re-fetching

# Daily close cache for ATR (longer TTL)
_DAILY_CLOSE_CACHE: Dict[str, Tuple[float, List[float]]] = {}
_DAILY_CLOSE_TTL: float = 6 * 3600.0


# ─────────────────────────────────────────────────────────────────────────────
# Real stock price via Yahoo Finance (public, no auth)
# ─────────────────────────────────────────────────────────────────────────────

def get_stock_price(symbol: str) -> Optional[float]:
    """
    Fetch the latest real market price for a US-listed stock/ETF from
    Yahoo Finance public API.  No API key required.

    Returns None on any failure so callers can decide on a fallback.
    """
    global _PRICE_CACHE, _PRICE_CACHE_TS

    now = time.time()
    # Per-symbol TTL check
    if symbol in _PRICE_CACHE and (now - _PRICE_CACHE_TS.get(symbol, 0.0)) < _PRICE_CACHE_TTL:
        return _PRICE_CACHE[symbol]

    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1m&range=1d"
    )
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PolymarketTrader/1.0)"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        price = data["chart"]["result"][0]["meta"]["regularMarketPrice"]
        price = float(price)
        _PRICE_CACHE[symbol] = price
        _PRICE_CACHE_TS[symbol] = now
        logger.debug(f"Yahoo price {symbol}: ${price:.2f}")
        return price
    except Exception as e:
        logger.warning(f"Yahoo Finance price fetch failed for {symbol}: {e}")
        return None


def get_stock_price_with_fallback(symbol: str) -> Optional[float]:
    """
    Get real stock price; fall back to the secondary Yahoo endpoint, then the
    last known cache value. Returns None when no real price is available.

    Callers MUST handle None by skipping the action this cycle. There is no
    synthetic default price: a hardcoded fallback (previously 100.0) marked a
    $543 NOC position at $100 on 2026-11-23 and booked a fake -$366 loss.
    """
    price = get_stock_price(symbol)
    if price is not None:
        return price
    # Try secondary Yahoo endpoint
    try:
        url2 = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}?interval=1m&range=1d"
        req = urllib.request.Request(url2, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        price = float(data["chart"]["result"][0]["meta"]["regularMarketPrice"])
        _PRICE_CACHE[symbol] = price
        _PRICE_CACHE_TS[symbol] = time.time()
        return price
    except Exception:
        pass
    # Last resort: stale cache
    if symbol in _PRICE_CACHE:
        logger.warning(f"Using stale cache price for {symbol}: ${_PRICE_CACHE[symbol]:.2f}")
        return _PRICE_CACHE[symbol]
    logger.error(f"No price available for {symbol} - returning None (no synthetic fallback)")
    return None


# A mark more than this far from the previous stored mark is treated as bad
# data and skipped for the cycle. Marks refresh every 15 min during market
# hours; the largest real move seen across a weekend was ~15% (ETHA, Nov 2026).
MAX_MARK_JUMP_FRACTION = 0.35


def invalidate_price_cache():
    """Force fresh price fetch on next call (all symbols)."""
    global _PRICE_CACHE_TS
    _PRICE_CACHE_TS = {}


def _build_factor_bucket_map() -> Dict[str, str]:
    """Return {symbol: bucket_name} for configured factor buckets."""
    bucket_map: Dict[str, str] = {}
    for bucket, symbols in FACTOR_BUCKETS.items():
        for sym in symbols:
            bucket_map[str(sym).upper()] = bucket
    return bucket_map


# ─────────────────────────────────────────────────────────────────────────────
# Helpers: equity & notional
# ─────────────────────────────────────────────────────────────────────────────

def current_equity() -> float:
    """
    Compute current virtual equity:
      ACCOUNT_EQUITY_USD + sum(realized_pnl for all CLOSED rows)
    Returns ACCOUNT_EQUITY_USD if trades.csv is empty or missing.
    """
    try:
        df = _load_trades_df(normalize=True)
        if df.empty or "realized_pnl" not in df.columns:
            return ACCOUNT_EQUITY_USD
        closed = df[df["status"] == "CLOSED"]
        realized = closed["realized_pnl"].apply(
            lambda x: float(x) if str(x) not in ("", "nan") else 0.0
        ).sum()
        return round(ACCOUNT_EQUITY_USD + realized, 6)
    except Exception as e:
        logger.warning(f"Could not compute equity: {e}")
        return ACCOUNT_EQUITY_USD


def total_open_notional() -> float:
    """Sum of mark_price * quantity for all OPEN rows."""
    try:
        df = _load_trades_df(normalize=True)
        if df.empty:
            return 0.0
        open_df = df[df["status"] == "OPEN"]
        if open_df.empty:
            return 0.0
        notional = (
            open_df["mark_price"].apply(lambda x: float(x) if str(x) not in ("", "nan") else 0.0)
            * open_df["quantity"].apply(lambda x: float(x) if str(x) not in ("", "nan") else 0.0)
        ).sum()
        return round(notional, 6)
    except Exception as e:
        logger.warning(f"Could not compute open notional: {e}")
        return 0.0


# ─────────────────────────────────────────────────────────────────────────────
# Helpers: trading-day counter
# ─────────────────────────────────────────────────────────────────────────────

def trading_days_since(open_date_iso: str) -> int:
    """
    Count US market trading days between open_date and today (UTC),
    skipping weekends and market holidays (market_calendar).
    """
    try:
        open_dt = datetime.fromisoformat(str(open_date_iso).replace("Z", "+00:00"))
        now     = datetime.now(timezone.utc)
        count   = 0
        cursor  = open_dt.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        end     = now.replace(hour=0, minute=0, second=0, microsecond=0)
        while cursor <= end:
            if is_trading_day(cursor.date()):
                count += 1
            cursor += timedelta(days=1)
        return count
    except Exception:
        return 0


# ─────────────────────────────────────────────────────────────────────────────
# Volatility estimate (stock-level, using DEFAULT_SL_FRACTION as base)
# ─────────────────────────────────────────────────────────────────────────────

def estimate_stock_volatility(symbol: str) -> float:
    """
    Return a reasonable stop-loss fraction for a stock/ETF.
    Uses DEFAULT_SL_FRACTION (5%) as the baseline.
    Future: could fetch historical daily returns from Yahoo.
    """
    # Well-known approximate daily volatility bands
    VOL_OVERRIDES = {
        "IBIT":  0.06,  # Bitcoin ETF — more volatile
        "ETHA":  0.07,  # Ethereum ETF
        "MSTR":  0.10,  # MicroStrategy — very volatile
        "NVDA":  0.05,
        "TSLA":  0.07,
        "QQQ":   0.03,
        "SPY":   0.02,
        "TLT":   0.02,
        "IEF":   0.015,
        "GLD":   0.02,
        "XLE":   0.03,
        "LMT":   0.025,
        "NOC":   0.025,
        "RTX":   0.025,
        "ITA":   0.03,
        "GD":    0.025,
        "PLTR":  0.07,
    }
    return VOL_OVERRIDES.get(symbol, DEFAULT_SL_FRACTION)


def _get_daily_closes(symbol: str, lookback_days: int) -> Optional[List[float]]:
    """Fetch daily close prices from Yahoo; returns newest-to-oldest list."""
    now = time.time()
    cache = _DAILY_CLOSE_CACHE.get(symbol)
    if cache and (now - cache[0]) < _DAILY_CLOSE_TTL:
        return cache[1]

    range_days = max(lookback_days * 3, 60)
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1d&range={range_days}d"
    )
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PolymarketTrader/1.0)"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        closes = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        closes = [float(c) for c in closes if c is not None]
        if len(closes) < lookback_days + 1:
            return None
        closes = list(reversed(closes))
        _DAILY_CLOSE_CACHE[symbol] = (now, closes)
        return closes
    except Exception as e:
        logger.warning(f"ATR daily close fetch failed for {symbol}: {e}")
        return None


def crypto_trend_sign(symbol: str) -> Optional[int]:
    """
    Direction of the underlying coin's trailing CRYPTO_TREND_LOOKBACK_DAYS return,
    measured on the last COMPLETED daily close (today's partial bar is ignored).
    Returns +1 (up), -1 (down), or None if the data is unavailable or flat.
    """
    underlying = CRYPTO_TREND_UNDERLYING.get(symbol.upper())
    if not underlying:
        return None
    closes = _get_daily_closes(underlying, CRYPTO_TREND_LOOKBACK_DAYS + 2)  # newest first
    if not closes or len(closes) < CRYPTO_TREND_LOOKBACK_DAYS + 2:
        return None
    last_complete, base = closes[1], closes[1 + CRYPTO_TREND_LOOKBACK_DAYS]
    if base <= 0 or last_complete == base:
        return None
    return 1 if last_complete > base else -1


def compute_atr_stop_distance(symbol: str, entry_price: float) -> float:
    """
    Returns stop distance in dollars using ATR (close-to-close proxy).
    Falls back to DEFAULT_SL_FRACTION if ATR unavailable.
    """
    fallback = entry_price * DEFAULT_SL_FRACTION
    closes = _get_daily_closes(symbol, ATR_LOOKBACK_DAYS)
    if not closes:
        logger.warning(f"ATR fallback for {symbol}: using DEFAULT_SL_FRACTION")
        return fallback

    # Use absolute close-to-close changes as ATR proxy.
    diffs = [abs(closes[i] - closes[i + 1]) for i in range(len(closes) - 1)]
    if len(diffs) < ATR_LOOKBACK_DAYS:
        logger.warning(f"ATR fallback for {symbol}: insufficient daily history")
        return fallback

    atr = sum(diffs[:ATR_LOOKBACK_DAYS]) / float(ATR_LOOKBACK_DAYS)
    atr_dist = atr * ATR_MULTIPLIER
    floor_dist = entry_price * ATR_MIN_STOP_FRACTION
    sl_dist = max(atr_dist, floor_dist)
    if atr_dist < floor_dist:
        logger.info(
            "ATR floor applied %s: atr_dist=%.2f < floor=%.2f (%.1f%% of entry)",
            symbol, atr_dist, floor_dist, ATR_MIN_STOP_FRACTION * 100.0,
        )
    logger.info(
        "ATR stop %s: atr=%.2f mult=%.2f sl_dist=%.2f",
        symbol,
        atr,
        ATR_MULTIPLIER,
        sl_dist,
    )
    return sl_dist


def compute_live_vol_ratio(symbol: str, lookback_days: int = 30) -> float:
    """
    Fetches real daily price history from Yahoo Finance and computes the
    ratio of yesterday's 1-day absolute return to the recent average.
    Returns 1.0 if data unavailable (fail open).
    """
    # Keep a longer range than lookback to tolerate sparse/missing candles.
    range_days = max(lookback_days * 2, 60)
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?interval=1d&range={range_days}d"
    )
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PolymarketTrader/1.0)"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        closes = data["chart"]["result"][0]["indicators"]["quote"][0]["close"]
        closes = [float(c) for c in closes if c is not None]
        if len(closes) < lookback_days + 2:
            return 1.0

        returns = [abs(closes[i] / closes[i - 1] - 1.0) for i in range(1, len(closes))]
        if len(returns) < lookback_days + 1:
            return 1.0

        one_day = returns[-1]
        avg_lookback = sum(returns[-(lookback_days + 1):-1]) / float(lookback_days)
        if avg_lookback == 0:
            return 1.0

        ratio = one_day / avg_lookback
        logger.debug(
            "Vol ratio %s: 1d=%.4f %dd_avg=%.4f ratio=%.2f",
            symbol,
            one_day,
            lookback_days,
            avg_lookback,
            ratio,
        )
        return ratio
    except Exception as e:
        logger.warning(f"Vol ratio fetch failed for {symbol}: {e} — defaulting to 1.0")
        return 1.0


# ─────────────────────────────────────────────────────────────────────────────
# Position loader
# ─────────────────────────────────────────────────────────────────────────────

def load_open_positions() -> Dict[str, Dict]:
    """Returns {symbol: trade_row_dict} for all OPEN rows."""
    try:
        df = _load_trades_df(normalize=True)
        if df.empty:
            return {}
        open_df = df[df["status"] == "OPEN"]
        return {row["symbol"]: row.to_dict() for _, row in open_df.iterrows()}
    except Exception as e:
        logger.warning(f"Could not load open positions: {e}")
        return {}


def _parse_iso_utc(raw_ts: str) -> Optional[datetime]:
    """Parse stored timestamps into UTC datetimes."""
    try:
        ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
    except Exception:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def _load_market_signal_cooldowns(now_utc: datetime) -> Dict[Tuple[str, str], float]:
    """
    Return active cooldowns as {(market_id, side): remaining_hours}.
    """
    cooldowns: Dict[Tuple[str, str], float] = {}
    try:
        conn = sqlite3.connect(DB_PATH)
        rows = conn.execute(
            "SELECT market_id, side, last_trade_ts FROM market_signal_cooldowns"
        ).fetchall()
        conn.close()
    except Exception as e:
        logger.warning(f"Could not read market_signal_cooldowns: {e}")
        return cooldowns

    for market_id, side, last_trade_ts in rows:
        ts = _parse_iso_utc(last_trade_ts)
        if ts is None:
            continue
        elapsed_hours = (now_utc - ts).total_seconds() / 3600.0
        remaining = MARKET_SIGNAL_COOLDOWN_HOURS - elapsed_hours
        if remaining > 0:
            cooldowns[(str(market_id), str(side).upper())] = remaining

    return cooldowns


def _load_symbol_reentry_cooldowns(now_utc: datetime) -> Dict[str, float]:
    """
    Return active symbol cooldowns as {symbol: remaining_hours} based on
    recently CLOSED trades in trades.csv.
    """
    cooldowns: Dict[str, float] = {}
    if SYMBOL_REENTRY_COOLDOWN_HOURS <= 0:
        return cooldowns

    try:
        df = _load_trades_df(normalize=True)
    except Exception as e:
        logger.warning(f"Could not read trades for symbol cooldowns: {e}")
        return cooldowns

    if df.empty:
        return cooldowns

    closed_df = df[df["status"] == "CLOSED"]
    if closed_df.empty:
        return cooldowns

    for _, row in closed_df.iterrows():
        symbol = str(row.get("symbol", "")).strip().upper()
        if not symbol:
            continue

        close_ts_raw = row.get("close_date", "")
        if not close_ts_raw or str(close_ts_raw).lower() == "nan":
            close_ts_raw = row.get("timestamp", "")

        close_ts = _parse_iso_utc(close_ts_raw)
        if close_ts is None:
            continue

        elapsed_hours = (now_utc - close_ts).total_seconds() / 3600.0
        remaining = SYMBOL_REENTRY_COOLDOWN_HOURS - elapsed_hours
        if remaining <= 0:
            continue

        prev = cooldowns.get(symbol)
        if prev is None or remaining > prev:
            cooldowns[symbol] = remaining

    return cooldowns


def _record_market_signal_cooldown(
    market_id: str,
    side: str,
    timestamp_iso: str,
    trade_id: str,
):
    """Store/update cooldown for a traded (market_id, side) pair."""
    if not market_id:
        return
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            """
            INSERT INTO market_signal_cooldowns (market_id, side, last_trade_ts, trade_id)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(market_id, side) DO UPDATE SET
                last_trade_ts=excluded.last_trade_ts,
                trade_id=excluded.trade_id
            """,
            (market_id, side.upper(), timestamp_iso, trade_id),
        )
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning(f"Could not persist market signal cooldown for {market_id}/{side}: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Signal selector
# ─────────────────────────────────────────────────────────────────────────────

def determine_side(signal: Dict) -> str:
    """
    Determine side from probability direction + inferred outcome sentiment.

    outcome_sentiment:
      - bullish: rising outcome probability implies BUY bias
      - bearish: rising outcome probability implies SELL bias
    """
    change_pp = float(signal.get("change_pp", 0.0) or 0.0)
    outcome_sentiment = str(signal.get("outcome_sentiment", "")).strip().lower()

    if outcome_sentiment not in {"bullish", "bearish"}:
        return "BUY" if change_pp > 0 else "SELL"

    prob_up_is_buy = outcome_sentiment == "bullish"
    if change_pp > 0:
        return "BUY" if prob_up_is_buy else "SELL"
    return "SELL" if prob_up_is_buy else "BUY"


def compute_theme_win_rate(theme: str) -> Optional[float]:
    """
    Rolling win rate for a theme computed from CLOSED trades in trades.csv.

    A "win" is a closed trade with realized_pnl > 0. Returns wins / total,
    or None if fewer than ENERGY_GEO_MIN_TRADES_FOR_GATE closed trades exist
    for that theme (insufficient data to gate on).
    """
    try:
        df = _load_trades_df(normalize=True)
    except Exception as e:
        logger.warning(f"Could not read trades for win-rate calc: {e}")
        return None

    if df.empty:
        return None

    closed = df[(df["status"] == "CLOSED") & (df["theme"] == theme)]
    total = len(closed)
    if total < ENERGY_GEO_MIN_TRADES_FOR_GATE:
        return None

    wins = 0
    for val in closed["realized_pnl"]:
        try:
            if float(val) > 0:
                wins += 1
        except (TypeError, ValueError):
            continue

    return wins / float(total)


def select_best_signal(signals: List[Dict]) -> Optional[Dict]:
    """
    Pick the highest-edge signal that:
      1. Is not already in an open position (same correlated instrument).
      2. Has a real stock price available from Yahoo Finance.
      3. Has enough room for a valid SL/TP (RR >= RR_MIN).
            4. Is not within market-side cooldown window.
    Returns None if nothing qualifies.
    """
    open_positions = load_open_positions()
    now_utc = datetime.now(timezone.utc)
    active_cooldowns = _load_market_signal_cooldowns(now_utc)
    active_symbol_cooldowns = _load_symbol_reentry_cooldowns(now_utc)
    bucket_map = _build_factor_bucket_map()
    open_buckets = {
        bucket_map.get(sym.upper())
        for sym in open_positions.keys()
        if bucket_map.get(sym.upper())
    }

    tradable = [
        s for s in signals
        if s.get("trade_eligible", True)
        and s.get("correlated_instrument", "NONE") != "NONE"
    ]

    vol_gate_active = VOL_GATE_ENABLED and VOL_GATE_MULTIPLIER > 0
    vol_gate_outcomes: Dict[str, Tuple[float, bool]] = {}

    def _log_vol_gate_summary() -> None:
        if not vol_gate_active:
            return

        if not vol_gate_outcomes:
            logger.info(
                "Vol gate active (threshold=%.2fx) but no candidate symbols reached gate evaluation",
                VOL_GATE_MULTIPLIER,
            )
            return

        checked_count = len(vol_gate_outcomes)
        blocked = [sym for sym, (_, passed) in vol_gate_outcomes.items() if not passed]
        passed = [sym for sym, (_, passed) in vol_gate_outcomes.items() if passed]

        logger.info(
            "Vol gate summary: checked=%d blocked=%d passed=%d (threshold=%.2fx)",
            checked_count,
            len(blocked),
            len(passed),
            VOL_GATE_MULTIPLIER,
        )
        if blocked and not passed:
            logger.info(
                "Vol gate blocked all evaluated symbols this cycle: %s",
                ", ".join(blocked),
            )

    if not tradable:
        _log_vol_gate_summary()
        return None
    tradable.sort(key=lambda x: x.get("edge_score", 0), reverse=True)

    # Count-based cap: max MAX_OPEN_POSITIONS concurrent trades
    if len(open_positions) >= MAX_OPEN_POSITIONS:
        logger.info(f"Skip: position count cap reached ({len(open_positions)}/{MAX_OPEN_POSITIONS})")
        _log_vol_gate_summary()
        return None

    vol_ratio_cache: Dict[str, float] = {}
    trend_cache: Dict[str, Optional[int]] = {}

    for sig in tradable:
        symbol = sig["correlated_instrument"]
        market_id = str(sig.get("market_id", ""))
        side = determine_side(sig).upper()
        outcome_sentiment = str(sig.get("outcome_sentiment", "")).strip().lower()

        if symbol in open_positions:
            continue

        if outcome_sentiment == "neutral":
            logger.info("Skip %s [%s]: outcome sentiment neutral", symbol, side)
            continue

        # ── paused themes: no new entries (open positions still exit normally) ──
        if sig.get("theme") in PAUSED_THEMES:
            logger.info("Skip %s [%s]: theme '%s' paused for new entries",
                        symbol, side, sig.get("theme"))
            continue

        # ── crypto trend filter: trade only with the coin's 28-day trend ──
        if CRYPTO_TREND_FILTER_ENABLED and sig.get("theme") == "crypto_major":
            trend = trend_cache.get(symbol)
            if symbol not in trend_cache:
                trend = crypto_trend_sign(symbol)
                trend_cache[symbol] = trend
            if trend is None:
                logger.info("Skip %s [%s]: crypto trend filter - no %dd trend data (fail closed)",
                            symbol, side, CRYPTO_TREND_LOOKBACK_DAYS)
                continue
            if (side == "BUY" and trend < 0) or (side == "SELL" and trend > 0):
                logger.info("Skip %s [%s]: crypto trend filter - against %dd trend (%s)",
                            symbol, side, CRYPTO_TREND_LOOKBACK_DAYS, "up" if trend > 0 else "down")
                continue

        # ── energy_geopolitics theme gate ────────────────────────────────
        if sig.get("theme") == "energy_geopolitics":
            direction_logic = str(sig.get("direction_logic", "")).strip().lower()
            if direction_logic == "case_by_case":
                logger.info(
                    "Skip %s [%s]: energy_geopolitics gate - case_by_case direction blocked",
                    symbol,
                    side,
                )
                continue

            win_rate = compute_theme_win_rate("energy_geopolitics")
            if win_rate is not None and win_rate > ENERGY_GEO_WINRATE_RELAX_TRIGGER:
                eg_threshold = ENERGY_GEO_EDGE_THRESHOLD_RELAXED
            else:
                eg_threshold = ENERGY_GEO_EDGE_THRESHOLD_DEFAULT

            edge = float(sig.get("edge_score", 0.0) or 0.0)
            if edge < eg_threshold:
                wr_str = f"{win_rate*100:.0f}%" if win_rate is not None else "n/a"
                logger.info(
                    "Skip %s [%s]: energy_geopolitics gate (edge=%.2f < threshold=%.2f, win_rate=%s)",
                    symbol,
                    side,
                    edge,
                    eg_threshold,
                    wr_str,
                )
                continue

        # global_macro theme gate (mirrors energy_geopolitics gate)
        if sig.get("theme") == "global_macro":
            gm_win_rate = compute_theme_win_rate("global_macro")
            if gm_win_rate is not None and gm_win_rate > GLOBAL_MACRO_WINRATE_RELAX_TRIGGER:
                gm_threshold = GLOBAL_MACRO_EDGE_THRESHOLD_RELAXED
            else:
                gm_threshold = GLOBAL_MACRO_EDGE_THRESHOLD_DEFAULT

            gm_edge = float(sig.get("edge_score", 0.0) or 0.0)
            if gm_edge < gm_threshold:
                gm_wr = ("%.0f%%" % (gm_win_rate * 100)) if gm_win_rate is not None else "n/a"
                logger.info(
                    "Skip %s [%s]: global_macro gate (edge=%.2f < threshold=%.2f, win_rate=%s)",
                    symbol, side, gm_edge, gm_threshold, gm_wr,
                )
                continue

        bucket = bucket_map.get(symbol.upper())
        if bucket and bucket in open_buckets:
            logger.info("Skip %s [%s]: factor bucket '%s' already occupied", symbol, side, bucket)
            continue

        symbol_remaining = active_symbol_cooldowns.get(symbol)
        if symbol_remaining is not None:
            logger.info(
                "Skip %s [%s]: symbol cooldown active for %.2fh",
                symbol,
                side,
                symbol_remaining,
            )
            continue

        if market_id:
            remaining = active_cooldowns.get((market_id, side))
            if remaining is not None:
                logger.info(
                    "Skip %s [%s]: market cooldown active for %.2fh (market_id=%s)",
                    symbol,
                    side,
                    remaining,
                    market_id,
                )
                continue

        # Entry-side resolution guard: do not open a trade on a market whose
        # Polymarket thesis has already resolved (the equity has repriced).
        if _entry_market_resolved(market_id):
            logger.info(
                "Skip %s [%s]: market already resolved (market_id=%s)",
                symbol, side, market_id[:16] if market_id else "",
            )
            continue

        if vol_gate_active and symbol != "NONE":
            vol_ratio = vol_ratio_cache.get(symbol)
            if vol_ratio is None:
                vol_ratio = compute_live_vol_ratio(symbol)
                vol_ratio_cache[symbol] = vol_ratio

            if symbol not in vol_gate_outcomes:
                is_pass = vol_ratio <= VOL_GATE_MULTIPLIER
                vol_gate_outcomes[symbol] = (vol_ratio, is_pass)
                logger.info(
                    "Vol gate check %s: %s (1d/30d ratio=%.2f vs %.2fx threshold)",
                    symbol,
                    "PASS" if is_pass else "BLOCK",
                    vol_ratio,
                    VOL_GATE_MULTIPLIER,
                )

            if vol_ratio > VOL_GATE_MULTIPLIER:
                continue

            # Continuous sizing: scale risk for elevated vol below hard block.
            if vol_ratio >= 1.5:
                sig["risk_pct_override"] = RISK_PCT * 0.5
            elif vol_ratio >= 1.25:
                sig["risk_pct_override"] = RISK_PCT * 0.75
            else:
                sig["risk_pct_override"] = RISK_PCT
            sig["vol_ratio"] = vol_ratio

        # Fetch real stock price
        entry = get_stock_price(symbol)
        if entry is None:
            logger.debug(f"Skip {symbol}: could not fetch stock price")
            continue

        sl_dist = compute_atr_stop_distance(symbol, entry)

        if sl_dist <= 0:
            logger.debug(f"Skip {symbol}: sl_dist=0")
            continue

        _log_vol_gate_summary()
        return sig

    _log_vol_gate_summary()
    return None


# ─────────────────────────────────────────────────────────────────────────────
# Entry: place a new simulated trade
# ─────────────────────────────────────────────────────────────────────────────

def place_paper_trade(signal: Dict) -> Optional[Dict]:
    """
    Size and open a new simulated position using REAL stock prices.

    Sizing logic:
      risk_dollar  = RISK_PCT * current_equity          (default $10)
      sl_fraction  = stock volatility estimate (DEFAULT_SL_FRACTION = 5%)
      sl_distance  = entry_price * sl_fraction          (in dollars)
      quantity     = risk_dollar / sl_distance           (fractional shares)
      tp_distance  = sl_distance * RR_MIN                (default 2×)

      For BUY:  stop_loss = entry - sl_distance
                take_profit = entry + tp_distance
      For SELL: stop_loss = entry + sl_distance
                take_profit = entry - tp_distance

    Trade is rejected (returns None) if:
      - Yahoo Finance price unavailable
      - tp/sl ratio < RR_MIN
      - Adding this position would push aggregate notional > MAX_EXPOSURE_PCT * equity
    """
    symbol    = signal["correlated_instrument"]
    side      = determine_side(signal)
    market_id = signal.get("market_id", "")
    now_iso   = datetime.now(timezone.utc).isoformat()

    # ── Real stock entry price ─────────────────────────────────────────────
    entry = get_stock_price_with_fallback(symbol)
    if entry is None:
        logger.error(f"Trade skipped for {symbol}: no real price available")
        return None
    logger.info(f"Stock price fetch: {symbol} = ${entry:.2f}")

    sl_dist   = compute_atr_stop_distance(symbol, entry)
    tp_dist   = sl_dist * RR_MIN

    if sl_dist <= 0:
        logger.warning(f"Cannot size trade for {symbol}: sl_dist=0")
        return None

    equity       = current_equity()
    effective_risk_pct = float(signal.get("risk_pct_override", RISK_PCT))
    if "vol_ratio" in signal:
        logger.info(
            "Vol sizing %s: ratio=%.2f risk_pct=%.3f",
            symbol,
            float(signal.get("vol_ratio", 1.0)),
            effective_risk_pct,
        )
    risk_dollar  = effective_risk_pct * equity          # $10 on a $1,000 account
    qty_risk     = risk_dollar / sl_dist      # risk-based quantity

    quantity = round(qty_risk, 6)  # fractional shares, risk-sized only

    if quantity < 0.0001:
        logger.info(f"Trade skipped — quantity too small after exposure cap ({quantity:.6f})")
        return None

    # Direction-aware SL/TP
    if side == "BUY":
        stop_loss   = round(entry - sl_dist, 4)
        take_profit = round(entry + tp_dist, 4)
    else:
        stop_loss   = round(entry + sl_dist, 4)
        take_profit = round(entry - tp_dist, 4)

    notional = entry * quantity

    trade_id  = str(uuid.uuid4())[:8]
    signal_id = market_id[:16]

    logger.info(
        f"Simulated trade only (IBKR disabled in Computer): "
        f"{side} {quantity:.4f}× {symbol} @ ${entry:.2f} | "
        f"SL=${stop_loss:.2f}  TP=${take_profit:.2f} | "
        f"risk=${risk_dollar:.2f}  notional=${notional:.2f}  equity=${equity:.2f} | "
        f"[trade_id={trade_id}, signal={signal['market_name'][:50]}]"
    )

    trade = {
        "trade_id":        trade_id,
        "signal_id":       signal_id,
        "timestamp":       now_iso,
        "symbol":          symbol,
        "side":            side,
        "quantity":        quantity,
        "entry_price":     round(entry, 4),
        "mark_price":      round(entry, 4),
        "unrealized_pnl":  0.0,
        "stop_loss":       stop_loss,
        "take_profit":     take_profit,
        "open_date":       now_iso,
        "close_date":      "",
        "realized_pnl":    "",
        "close_reason":    "",
        "market_id":       market_id,
        "market_name":     signal.get("market_name", ""),
        "edge_score":      signal.get("edge_score", 0),
        "execution_venue": EXECUTION_VENUE,
        "broker":          BROKER,
        "status":          "OPEN",
        "theme":           signal.get("theme", "unclassified"),
    }

    _append_trade_row(trade)
    _record_market_signal_cooldown(market_id, side, now_iso, trade_id)
    logger.info(
        f"Trade appended: {trade_id} — {side} {quantity:.6f}× {symbol} "
        f"@ ${entry:.2f}  SL=${stop_loss:.2f}  TP=${take_profit:.2f}  [simulated]"
    )
    return trade


def _append_trade_row(trade: Dict):
    """Append one trade dict to trades.csv, creating the file+header if needed."""
    file_exists = os.path.exists(TRADES_CSV)
    
    needs_header = True
    if file_exists:
        try:
            with open(TRADES_CSV, "r") as f:
                first_line = f.readline()
                if "trade_id" in first_line:
                    needs_header = False
        except Exception:
            pass

    with open(TRADES_CSV, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        if needs_header:
            writer.writeheader()
        writer.writerow(trade)


# ─────────────────────────────────────────────────────────────────────────────
# Cycle: mark + auto-close open positions
# ─────────────────────────────────────────────────────────────────────────────

def get_market_resolution_probability(conn, market_id: str):
    # Highest current outcome probability for a market_id, or None on any miss.
    if not market_id or str(market_id).strip() == "":
        return None
    try:
        row = conn.execute(
            "SELECT MAX(current_price) FROM outcomes WHERE market_id=?",
            (market_id,),
        ).fetchone()
    except Exception as e:
        logger.warning("Resolution check DB error for market_id=%s: %s", str(market_id)[:16], e)
        return None
    if not row or row[0] is None:
        return None
    try:
        return float(row[0])
    except (TypeError, ValueError):
        return None


def check_resolution_exit(conn, market_id: str, trade_id: str = "") -> bool:
    # True if the triggering Polymarket market has effectively resolved.
    # Fails open (returns False) with a warning when probability is unavailable.
    prob = get_market_resolution_probability(conn, market_id)
    if prob is None:
        logger.warning(
            "Resolution check skipped [%s]: no probability for market_id=%s (fail open)",
            trade_id, str(market_id)[:16],
        )
        return False
    if prob >= RESOLUTION_EXIT_PROB_HIGH or prob <= RESOLUTION_EXIT_PROB_LOW:
        logger.info(
            "Resolution check [%s] market=%s: prob=%.2f -> RESOLUTION_EXIT",
            trade_id, str(market_id)[:16], prob,
        )
        return True
    return False


def _entry_market_resolved(market_id: str) -> bool:
    # Entry-side resolution guard: True if the triggering Polymarket market has
    # already effectively resolved (max outcome prob >= HIGH or <= LOW), so a new
    # trade would open on a dead thesis. Mirrors the exit-side check; opens its
    # own short-lived connection and fails open (returns False) on any DB miss.
    if not RESOLUTION_EXIT_ENABLED or not market_id:
        return False
    try:
        conn = sqlite3.connect(DB_PATH)
    except Exception as e:
        logger.warning("Entry resolution guard: DB open failed (%s) - failing open", e)
        return False
    try:
        prob = get_market_resolution_probability(conn, market_id)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if prob is None:
        return False
    return prob >= RESOLUTION_EXIT_PROB_HIGH or prob <= RESOLUTION_EXIT_PROB_LOW


def update_mark_prices():
    """
    For every OPEN position:
      1. Fetch the latest REAL stock price from Yahoo Finance.
      2. Recompute unrealized P&L in USD.
      3. Check close triggers: SL, TP, max holding period.
      4. If triggered → close the position.

    No broker connection is made.  All prices come from Yahoo Finance public API.
    """
    try:
        df = _load_trades_df(normalize=True)
    except Exception as e:
        logger.warning(f"Could not read trades.csv: {e}")
        return

    if df.empty:
        logger.info("trades.csv is empty — nothing to mark")
        return

    open_mask = df["status"] == "OPEN"
    if not open_mask.any():
        logger.info("No open positions to mark")
        return

    # Invalidate cache so we get fresh prices this cycle
    invalidate_price_cache()

    # Single DB connection for resolution-exit checks this cycle (read-only).
    res_conn = None
    if RESOLUTION_EXIT_ENABLED:
        try:
            res_conn = sqlite3.connect(DB_PATH)
        except Exception as e:
            logger.warning("Resolution exit disabled this cycle: could not open DB: %s", e)
            res_conn = None

    updated = 0

    for idx, row in df[open_mask].iterrows():
        symbol    = str(row.get("symbol", ""))
        market_id = str(row.get("market_id", ""))
        trade_id  = str(row.get("trade_id", ""))
        side      = str(row.get("side", "BUY"))
        entry     = _safe_float(row.get("entry_price"), 0.0)
        qty       = _safe_float(row.get("quantity"), 0.0)
        sl        = _safe_float(row.get("stop_loss"), None)
        tp        = _safe_float(row.get("take_profit"), None)
        open_date = str(row.get("open_date", row.get("timestamp", "")))
        side_mult = 1.0 if side == "BUY" else -1.0

        # ── Real stock price mark ──────────────────────────────────────────
        mark = get_stock_price_with_fallback(symbol)
        if mark is None:
            logger.error(
                f"Mark skipped {symbol} [{trade_id}]: no real price - "
                f"no SL/TP/resolution/time checks this cycle, retrying next cycle"
            )
            continue

        prev_mark = _safe_float(row.get("mark_price"), None)
        if prev_mark and prev_mark > 0 and abs(mark / prev_mark - 1.0) > MAX_MARK_JUMP_FRACTION:
            logger.error(
                f"Mark skipped {symbol} [{trade_id}]: price {mark:.2f} is "
                f"{(mark / prev_mark - 1.0) * 100:+.1f}% vs previous mark {prev_mark:.2f} "
                f"(limit {MAX_MARK_JUMP_FRACTION * 100:.0f}%) - treating as bad data"
            )
            continue

        upnl = round((mark - entry) * qty * side_mult, 4)

        df.loc[idx, "mark_price"]     = round(mark, 4)
        df.loc[idx, "unrealized_pnl"] = upnl
        updated += 1

        logger.debug(
            f"Mark {symbol} [{trade_id}]: entry=${entry:.2f} → mark=${mark:.2f} "
            f"upnl=${upnl:+.2f}"
        )

        # ── Breakeven + trailing stop adjustment ──────────────────────────
        # Ratchet the stop up as the position moves into profit so winners
        # keep more of their gains instead of leaking back to a TIME_EXIT.
        new_sl = _compute_trailed_stop(side, entry, mark, tp, sl)
        if new_sl is not None:
            tp_dist = abs(tp - entry) if tp is not None else 0.0
            progress = ((mark - entry) * side_mult / tp_dist) if tp_dist > 0 else 0.0
            logger.info(
                "Trail stop adjusted %s [%s]: SL %.2f -> %.2f (progress=%.0f%%)",
                symbol,
                trade_id,
                sl if sl is not None else float("nan"),
                new_sl,
                progress * 100.0,
            )
            sl = new_sl
            df.loc[idx, "stop_loss"] = new_sl

        # ── Event-expiry (resolution) exit — highest priority ─────────────
        theme = str(row.get("theme", ""))
        close_reason = None
        if (res_conn is not None and theme not in RESOLUTION_EXIT_SKIP_THEMES
                and check_resolution_exit(res_conn, market_id, trade_id)):
            close_reason = "RESOLUTION_EXIT"

        # ── Close trigger checks (SL / TP / TIME_EXIT) ────────────────────
        if close_reason is None:
            close_reason = _check_close_triggers(
                side=side,
                mark=mark,
                sl=sl,
                tp=tp,
                open_date=open_date,
                entry=entry,
                now_utc=datetime.now(timezone.utc),
                min_hold_hours=MIN_HOLD_MARKET_HOURS,
                max_hold_days=_max_hold_days_for_theme(theme),
                use_tp=theme not in THEMES_WITHOUT_TP,
            )

        # ── Crypto trend exit: the 28-day trend flipped against the position ──
        if close_reason is None and CRYPTO_TREND_EXIT_ENABLED and theme == "crypto_major":
            trend = crypto_trend_sign(symbol)
            if trend is not None and trend == -int(side_mult):
                logger.info("Trend exit %s [%s]: %dd trend now %s, against the position",
                            symbol, trade_id, CRYPTO_TREND_LOOKBACK_DAYS, "up" if trend > 0 else "down")
                close_reason = "TREND_EXIT"

        # A stop that had already been trailed to breakeven or better is a
        # profit-locking exit, not a stop-out: label it TRAIL_STOP so reports
        # don't count it alongside losing SL_HITs.
        if close_reason == "SL_HIT" and sl is not None and (sl - entry) * side_mult >= 0:
            close_reason = "TRAIL_STOP"

        if close_reason:
            realized = upnl
            close_ts = datetime.now(timezone.utc).isoformat()

            df.loc[idx, "status"]        = "CLOSED"
            df.loc[idx, "close_date"]    = close_ts
            df.loc[idx, "realized_pnl"]  = realized
            df.loc[idx, "close_reason"]  = close_reason
            df.loc[idx, "unrealized_pnl"] = 0.0

            logger.info(
                f"Position CLOSED [{close_reason}] "
                f"{side} {qty:.4f}× {symbol} | "
                f"entry=${entry:.2f} exit=${mark:.2f} "
                f"realized_pnl=${realized:+.4f} | trade_id={trade_id}"
            )

    if res_conn is not None:
        try:
            res_conn.close()
        except Exception:
            pass

    try:
        df.to_csv(TRADES_CSV, index=False)
        closed_count = (df["status"] == "CLOSED").sum() - (~open_mask).sum()
        logger.info(
            f"Mark cycle complete: {updated} position(s) updated — "
            f"prices from Yahoo Finance (no broker connection)"
        )
    except Exception as e:
        logger.warning(f"Could not write trades.csv after mark: {e}")


# ─────────────────────────────────────────────────────────────────────────────
# Internal helpers
# ─────────────────────────────────────────────────────────────────────────────

def _compute_trailed_stop(
    side: str,
    entry: float,
    mark: float,
    tp: Optional[float],
    current_sl: Optional[float],
) -> Optional[float]:
    """
    Return an updated stop-loss if the position has moved far enough into
    profit to ratchet the stop, else None (leave stop unchanged).

    Progress is measured as the fraction of the take-profit distance covered:
        progress = (mark - entry) * side_mult / tp_dist   (0 at entry, 1 at TP)

    Rules (ratchet only — the stop never moves against the position):
      - progress >= TRAIL_STOP_TRIGGER_PCT:
            new_sl = mark - TRAIL_STOP_DISTANCE_PCT * tp_dist * side_mult
      - progress >= TRAIL_BREAKEVEN_TRIGGER_PCT:
            new_sl = entry (breakeven)
    """
    if tp is None or current_sl is None:
        return None

    side_mult = 1.0 if side == "BUY" else -1.0
    tp_dist = abs(tp - entry)
    if tp_dist <= 0:
        return None

    progress = (mark - entry) * side_mult / tp_dist

    if progress >= TRAIL_STOP_TRIGGER_PCT:
        trail_dist = tp_dist * TRAIL_STOP_DISTANCE_PCT
        new_sl = mark - trail_dist * side_mult
    elif progress >= TRAIL_BREAKEVEN_TRIGGER_PCT:
        new_sl = entry
    else:
        return None

    # Ratchet: only move the stop in the profitable direction, never widen it.
    if side == "BUY":
        new_sl = max(new_sl, current_sl)
    else:  # SELL — stop sits above entry/mark, tighten downward toward mark
        new_sl = min(new_sl, current_sl)

    # No change if the ratchet didn't actually move the stop.
    if abs(new_sl - current_sl) < 1e-9:
        return None

    return round(new_sl, 4)


def _max_hold_days_for_theme(theme: str) -> int:
    # Per-theme maximum hold in trading days; falls back to the default.
    if not theme:
        return DEFAULT_MAX_HOLD_TRADING_DAYS
    return int(THEME_MAX_HOLD_TRADING_DAYS.get(str(theme).strip(), DEFAULT_MAX_HOLD_TRADING_DAYS))


def _check_close_triggers(
    side: str, mark: float,
    sl: Optional[float], tp: Optional[float],
    open_date: str,
    entry: float,
    now_utc: datetime,
    min_hold_hours: float,
    max_hold_days: int = MAX_HOLD_TRADING_DAYS,
    use_tp: bool = True,
) -> Optional[str]:
    """
    Return the close reason string if any trigger fires, else None.

    Trigger logic:
      BUY:  SL_HIT if mark <= sl  |  TP_HIT if mark >= tp
      SELL: SL_HIT if mark >= sl  |  TP_HIT if mark <= tp
      TIME_EXIT if trading_days > MAX_HOLD_TRADING_DAYS
    """
    days_open = trading_days_since(open_date)
    if days_open >= max_hold_days:
        return "TIME_EXIT"

    hours_open = 0.0
    opened = _parse_iso_utc(open_date)
    if opened is not None:
        hours_open = max(0.0, (now_utc - opened).total_seconds() / 3600.0)

    if sl is not None and tp is not None:
        if side == "BUY":
            if mark <= sl:
                sl_dist = abs(entry - sl)
                loss = max(0.0, entry - mark)
                if hours_open < min_hold_hours and sl_dist > 0 and loss < (2.0 * sl_dist):
                    logger.info(
                        "Hold gate %s: SL suppressed (hours=%.2f, loss=%.2f < 2x SL %.2f)",
                        side,
                        hours_open,
                        loss,
                        sl_dist,
                    )
                    return None
                return "SL_HIT"
            if use_tp and mark >= tp:
                return "TP_HIT"
        else:  # SELL
            if mark >= sl:
                sl_dist = abs(sl - entry)
                loss = max(0.0, mark - entry)
                if hours_open < min_hold_hours and sl_dist > 0 and loss < (2.0 * sl_dist):
                    logger.info(
                        "Hold gate %s: SL suppressed (hours=%.2f, loss=%.2f < 2x SL %.2f)",
                        side,
                        hours_open,
                        loss,
                        sl_dist,
                    )
                    return None
                return "SL_HIT"
            if use_tp and mark <= tp:
                return "TP_HIT"
    return None


def _safe_float(val, default=0.0):
    try:
        v = float(val)
        return v if not math.isnan(v) else default
    except (TypeError, ValueError):
        return default
