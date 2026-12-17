"""
Signal detection engine — v3.0 with strict economic relevance filter.

For each active market outcome, computes 24h probability change.
Flags moves > PRICE_MOVE_THRESHOLD pp as signals.

Each signal is enriched with:
  - theme      : one of the 6 allowed themes, or "none"
  - trade_eligible : True only if the market has a clear economic link
                     to the trading universe AND is not sports/entertainment/
                     novelty/celebrity noise
  - correlated_instrument : ticker or "NONE"

Only signals with trade_eligible=True are passed to trade_executor.
Non-tradable signals are still logged to signals.csv for audit purposes.
"""
import re
import sqlite3
import json
import logging
import csv
import os
from datetime import datetime, timezone, timedelta
from typing import List, Dict, Optional, Tuple

from config import (
    DB_PATH, SIGNALS_CSV, CORRELATIONS_JSON,
    PRICE_MOVE_THRESHOLD, MIN_HISTORY_HOURS_FOR_SIGNAL,
    NEAR_RESOLVED_PROB_LOW, NEAR_RESOLVED_PROB_HIGH,
    MIN_EDGE_SCORE, INSTRUMENT_QUALITY_HISTORY_WEIGHT, INSTRUMENT_QUALITY_BASE_WEIGHT,
)

logger = logging.getLogger(__name__)

BASE_DIR     = os.path.dirname(os.path.abspath(__file__))
WEIGHTS_JSON = os.path.join(BASE_DIR, "correlations_weights.json")

ALLOWED_THEMES = {
    "energy_geopolitics",
    "defense_geopolitics",
    "us_politics_macro",
    "global_macro",
    "tech_ai",
    "crypto_major",
}

# ── Load correlations ─────────────────────────────────────────────────────────

def load_correlations() -> Tuple[List[Dict], Dict]:
    """Load themes list and non_tradable_patterns from correlations.json."""
    with open(CORRELATIONS_JSON) as f:
        data = json.load(f)
    themes = data.get("themes", data.get("markets", []))
    non_tradable = data.get("non_tradable_patterns", {})
    return themes, non_tradable

def load_weights() -> Dict[str, Dict[str, float]]:
    if not os.path.exists(WEIGHTS_JSON):
        return {}
    try:
        with open(WEIGHTS_JSON) as f:
            return json.load(f).get("weights", {})
    except Exception as e:
        logger.warning(f"Could not load weights: {e}")
        return {}

_THEMES: Optional[List[Dict]] = None
_NON_TRADABLE: Optional[Dict] = None

def get_themes_and_patterns() -> Tuple[List[Dict], Dict]:
    global _THEMES, _NON_TRADABLE
    if _THEMES is None:
        _THEMES, _NON_TRADABLE = load_correlations()
    return _THEMES, _NON_TRADABLE

def invalidate_correlation_cache():
    global _THEMES, _NON_TRADABLE
    _THEMES = None
    _NON_TRADABLE = None

# ── Non-tradable pattern check (runs FIRST) ───────────────────────────────────

def is_non_tradable(question: str, non_tradable_patterns: Dict) -> Tuple[bool, str]:
    """
    Check question against all non-tradable pattern categories.
    Returns (is_blocked, reason_category).
    Runs before theme scoring — these signals are always trade_eligible=False.
    """
    q = question.lower()

    for category, patterns in non_tradable_patterns.items():
        if category == "description":
            continue
        for pattern in patterns:
            # Use substring match for simple strings, regex for patterns with wildcards
            try:
                if re.search(pattern.lower(), q):
                    return True, category
            except re.error:
                if pattern.lower() in q:
                    return True, category

    return False, ""

# Keywords this short (after trimming) must match as a whole word, so "eth"
# does not fire on "Hegseth" or "MegaETH" and "btc" not on "wbtc". Longer
# keywords keep substring matching (plurals such as "drones" still match).
SHORT_KEYWORD_MAX_LEN = 4


def keyword_in(keyword: str, text_lower: str) -> bool:
    kw = keyword.lower().strip()
    if not kw:
        return False
    if len(kw) > SHORT_KEYWORD_MAX_LEN:
        return kw in text_lower
    return re.search(r"(?<![a-z0-9])" + re.escape(kw) + r"(?![a-z0-9])", text_lower) is not None


# ── Theme scoring ─────────────────────────────────────────────────────────────

def score_themes(question: str, themes: List[Dict]) -> List[Tuple[str, int, Dict]]:
    """
    Score every theme by keyword overlap.
    Returns [(theme_id, score, theme_entry)] sorted descending.
    """
    q = question.lower()
    scored = []
    for entry in themes:
        theme_id = entry.get("theme", "none")
        keywords = entry.get("keywords", [])
        count = sum(1 for kw in keywords if keyword_in(kw, q))
        if count > 0:
            scored.append((theme_id, count, entry))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored

# ── Instrument picker ─────────────────────────────────────────────────────────

def pick_ticker(theme_id: str, theme_entry: Dict) -> str:
    """Select the highest-weight ticker for this theme from weights file."""
    weights = load_weights()
    theme_weights = weights.get(theme_id, {})
    tickers = theme_entry.get("tickers", [])

    if not tickers:
        return "NONE"
    if not theme_weights:
        return theme_entry.get("primary_ticker", tickers[0])

    candidates = [(t, theme_weights.get(t, 1.0)) for t in tickers]
    return max(candidates, key=lambda x: x[1])[0]

# ── Company-specific instrument override ─────────────────────────────────────

COMPANY_OVERRIDES = {
    "nvidia": "NVDA", "nvda": "NVDA",
    "microsoft": "MSFT", "msft": "MSFT", "azure": "MSFT",
    "apple": "AAPL", "aapl": "AAPL",
    "alphabet": "GOOGL", "google": "GOOGL", "googl": "GOOGL",
    "meta ": "META", "facebook": "META", "instagram": "META",
    "amazon": "AMZN", "amzn": "AMZN", "aws": "AMZN",
    "tesla": "TSLA", "tsla": "TSLA",
    "lockheed": "LMT", "lmt": "LMT",
    "northrop": "NOC", "noc": "NOC",
    "raytheon": "RTX", "rtx": "RTX",
    "general dynamics": "GD", "gd ": "GD",
    "palantir": "PLTR", "pltr": "PLTR",
    "exxon": "XOM", "xom": "XOM",
    "chevron": "CVX", "cvx": "CVX",
    "bitcoin": "IBIT", "btc ": "IBIT",
    "ethereum": "ETHA", "eth ": "ETHA",
}

def company_specific_ticker(question: str) -> Optional[str]:
    """Return a single-name ticker if the question clearly names a specific company."""
    q = question.lower()
    for keyword, ticker in COMPANY_OVERRIDES.items():
        if keyword_in(keyword, q):
            return ticker
    return None

# ── Main classification ────────────────────────────────────────────────────────

def classify_signal(market_question: str) -> Tuple[str, bool, str]:
    """
    Full classification pipeline for a market question.
    Returns (theme, trade_eligible, instrument).

    Steps:
      1. Non-tradable pattern check → if blocked, return (none, False, NONE)
      2. Theme keyword scoring → pick best theme
      3. If theme not in ALLOWED_THEMES → (none, False, NONE)
      4. Company-specific override for single-name instruments
      5. Dynamic weight-based ticker selection
      6. Return (theme, True, instrument)
    """
    themes, non_tradable = get_themes_and_patterns()

    # Step 1 — hard block on non-tradable patterns
    blocked, reason = is_non_tradable(market_question, non_tradable)
    if blocked:
        logger.debug(f"NON-TRADABLE [{reason}]: {market_question[:80]}")
        return "none", False, "NONE"

    # Step 2 — score themes
    scored = score_themes(market_question, themes)

    if not scored:
        return "none", False, "NONE"

    theme_id, score, theme_entry = scored[0]

    # Step 3 — must be an allowed theme
    if theme_id not in ALLOWED_THEMES:
        return "none", False, "NONE"

    # Additional eligibility check: celebrity/meme nominations in us_politics_macro
    if theme_id == "us_politics_macro":
        non_tradable_sigs = theme_entry.get("non_tradable_signals", [])
        q_lower = market_question.lower()
        # Check specifically for celebrity nominations flagged in non_tradable_patterns
        _, reason2 = is_non_tradable(market_question, {
            "celebrity_nominations": non_tradable.get("celebrity_nominations", []),
            "joke_novelty": non_tradable.get("joke_novelty", []),
        })
        if reason2:
            return "none", False, "NONE"

    # Step 4 — company-specific ticker override (for tech_ai, defense, energy single-names)
    override = company_specific_ticker(market_question)
    if override:
        instrument = override
    else:
        # Step 5 — weight-based ticker selection
        instrument = pick_ticker(theme_id, theme_entry)

    if not instrument or instrument == "":
        instrument = "NONE"

    trade_eligible = instrument != "NONE"

    logger.debug(
        f"CLASSIFY: theme={theme_id} score={score} instrument={instrument} "
        f"eligible={trade_eligible} | {market_question[:60]}"
    )

    return theme_id, trade_eligible, instrument


# Legacy wrapper — kept for backward compat
def find_instrument(market_question: str) -> Tuple[str, str, str]:
    """
    Returns (instrument, direction_logic, theme).
    Wraps classify_signal for compatibility with older call sites.
    """
    theme, trade_eligible, instrument = classify_signal(market_question)
    direction = "higher_prob_positive_outcome_means_long"
    themes, _ = get_themes_and_patterns()
    for entry in themes:
        if entry.get("theme") == theme:
            direction = entry.get("direction_logic", direction)
            break
    return instrument, direction, theme


def direction_logic_for_theme(theme_id: str) -> str:
    """Return configured direction logic for a classified theme."""
    if not theme_id or theme_id == "none":
        return "higher_prob_positive_outcome_means_long"

    themes, _ = get_themes_and_patterns()
    for entry in themes:
        if entry.get("theme") == theme_id:
            return entry.get("direction_logic", "higher_prob_positive_outcome_means_long")

    return "higher_prob_positive_outcome_means_long"


def correlation_quality_for_theme(theme_id: str) -> float:
    """Return the configured correlation_quality for a theme (default 1.0)."""
    if not theme_id or theme_id == "none":
        return 1.0

    themes, _ = get_themes_and_patterns()
    for entry in themes:
        if entry.get("theme") == theme_id:
            return float(entry.get("correlation_quality", 1.0))

    return 1.0


POSITIVE_OUTCOME_LABELS = {
    "yes", "y", "true", "up", "higher", "increase", "bull", "long", "pass", "win"
}

NEGATIVE_OUTCOME_LABELS = {
    "no", "n", "false", "down", "lower", "decrease", "bear", "short", "fail", "lose"
}


DIRECTION_HINTS = {
    "higher_prob_supply_shock_or_escalation_means_long": {
        "bullish": [
            # NOTE: "strait of hormuz" deliberately NOT listed - it is a location name, not a
            # directional signal, and it collided with "normal" in "Strait of Hormuz traffic
            # returns to normal?" causing a permanent 1-1 tie -> neutral.
            r"supply shock", r"disruption", r"escalat", r"attack", r"strike",
            r"conflict", r"war", r"sanction", r"closure", r"closed",
            # A blockade is a supply shock - but NOT when the question is about it being lifted.
            r"blockade(?!.*\b(lifted|lift|ended|removed)\b)",
        ],
        "bearish": [
            r"ceasefire", r"peace", r"de-escalat", r"truce", r"normal", r"resume", r"open shipping",
            r"end of military operations",
            # "Will ... the blockade of the Strait of Hormuz has been lifted?" -> supply returns.
            r"blockade.*\b(lifted|lift|ended|removed)\b",
        ],
    },
    "higher_prob_escalation_means_long": {
        "bullish": [
            r"escalat", r"attack", r"strike", r"missile", r"conflict", r"war", r"military operation",
            r"sanction",
        ],
        "bearish": [
            r"ceasefire", r"peace", r"de-escalat", r"truce", r"diplom", r"deal", r"withdraw",
            r"end of military operations",
        ],
    },
    "higher_prob_rate_cut_or_soft_landing_means_long_tlt": {
        "bullish": [
            # "rate cut" must not fire on "Will NO Fed rate cuts happen?" (that is hawkish).
            r"^(?!.*\bno (fed )?rate cuts?\b).*rate cut",
            r"cut rates", r"fed cut", r"dovish", r"soft landing", r"disinflation",
            r"cooling inflation", r"lower yields", r"easing",
            # Real Polymarket phrasing for cuts: "Will the Fed decrease interest rates by 25 bps".
            r"decrease interest rates", r"lower interest rates", r"reduce interest rates",
        ],
        "bearish": [
            r"rate hike", r"hike rates", r"hawkish", r"higher yields", r"inflation spike",
            r"sticky inflation", r"\bno (fed )?rate cuts?\b",
            # Synonym coverage: real Polymarket questions phrase hikes as "increase interest
            # rates" / "raise rates" rather than the literal "rate hike".
            r"increase interest rates", r"raise rates", r"rate increase", r"increase rates",
        ],
    },
    "higher_prob_permissive_regulation_or_positive_earnings_means_long": {
        "bullish": [
            r"approve", r"approval", r"permissive", r"deregulat", r"positive earnings", r"earnings beat",
            r"beat estimates", r"guidance raise",
        ],
        "bearish": [
            r"ban", r"crackdown", r"restrict", r"antitrust", r"fine", r"earnings miss", r"guidance cut",
            r"lawsuit",
        ],
    },
    "higher_prob_positive_crypto_outcome_means_long": {
        "bullish": [
            r"approve", r"approval", r"adoption", r"institutional", r"inflows", r"all-time high",
            r"bull market",
            # Price-level framings: most Polymarket crypto markets are threshold questions.
            r"reach \$", r"hit \$", r"above \$", r"exceed", r"surge", r"rally", r"new high",
        ],
        "bearish": [
            r"ban", r"crackdown", r"exploit", r"hack", r"lawsuit", r"rejection", r"delist",
            # Price-level framings (downside).
            r"dip to", r"drop to", r"fall to", r"fall below", r"below \$", r"crash", r"plunge",
        ],
    },
}

CASE_BY_CASE_BULLISH_HINTS = [
    r"ceasefire", r"peace", r"de-escalat", r"truce", r"deal", r"end of military operations",
    r"budget deal", r"avoid shutdown", r"stimulus", r"tax cut", r"deregulat",
    # Regulatory-clarity legislation: passage reduces uncertainty (market-positive), same
    # spirit as "deregulat" above.
    r"clarity act", r"market structure bill", r"regulatory framework",
]

CASE_BY_CASE_BEARISH_HINTS = [
    r"escalat", r"attack", r"strike", r"war", r"shutdown", r"default", r"tariff", r"sanction",
    r"recession", r"hard landing", r"impeach", r"crisis",
]


def _count_pattern_hits(question: str, patterns: List[str]) -> int:
    q = question.lower()
    hits = 0
    for pattern in patterns:
        try:
            if re.search(pattern, q):
                hits += 1
        except re.error:
            if pattern in q:
                hits += 1
    return hits


def _outcome_is_affirmative(outcome_name: str) -> Optional[bool]:
    label = str(outcome_name).strip().lower()
    if label in POSITIVE_OUTCOME_LABELS:
        return True
    if label in NEGATIVE_OUTCOME_LABELS:
        return False
    return None


def _resolve_tie_from_outcome(
    market_question: str,
    outcome_name: str,
    direction_logic: str,
) -> Optional[bool]:
    """
    When keyword matching ties, use outcome name to resolve direction.

    Returns True if event is bullish for the instrument, False if bearish,
    or None if ambiguous.
    """
    hints = DIRECTION_HINTS.get(str(direction_logic or "").strip().lower(), {})
    if not hints:
        return None

    bearish_present = _count_pattern_hits(market_question, hints.get("bearish", [])) > 0
    bullish_present = _count_pattern_hits(market_question, hints.get("bullish", [])) > 0

    if bearish_present and not bullish_present:
        event_is_bearish = True
    elif bullish_present and not bearish_present:
        event_is_bearish = False
    else:
        return None

    outcome_affirmative = _outcome_is_affirmative(outcome_name)
    if outcome_affirmative is None:
        return None

    if event_is_bearish:
        return False if outcome_affirmative else True
    return True if outcome_affirmative else False


def _event_is_bullish_for_symbol(
    market_question: str,
    direction_logic: str,
    outcome_name: str = "",
) -> Optional[bool]:
    logic = str(direction_logic or "").strip().lower()

    if logic == "higher_prob_positive_outcome_means_long":
        return True

    if logic == "case_by_case":
        bullish_hits = _count_pattern_hits(market_question, CASE_BY_CASE_BULLISH_HINTS)
        bearish_hits = _count_pattern_hits(market_question, CASE_BY_CASE_BEARISH_HINTS)
    else:
        hints = DIRECTION_HINTS.get(logic)
        if hints is None:
            return True if "means_long" in logic else None

        bullish_hits = _count_pattern_hits(market_question, hints["bullish"])
        bearish_hits = _count_pattern_hits(market_question, hints["bearish"])

    if bullish_hits == bearish_hits:
        return _resolve_tie_from_outcome(market_question, outcome_name, direction_logic)
    return bullish_hits > bearish_hits


def infer_outcome_sentiment(
    market_question: str,
    outcome_name: str,
    direction_logic: str,
) -> str:
    """
    Returns how a rise in this outcome's probability should map to the instrument:
      - "bullish" -> prob-up implies BUY bias
      - "bearish" -> prob-up implies SELL bias
    """
    event_bullish = _event_is_bullish_for_symbol(market_question, direction_logic, outcome_name)
    outcome_affirmative = _outcome_is_affirmative(outcome_name)

    if event_bullish is None:
        return "neutral"

    if outcome_affirmative is None:
        prob_up_is_bullish = event_bullish
    else:
        prob_up_is_bullish = event_bullish if outcome_affirmative else (not event_bullish)

    return "bullish" if prob_up_is_bullish else "bearish"


def _parse_db_timestamp(raw_ts: str) -> Optional[datetime]:
    """Parse SQLite timestamp strings into UTC-aware datetimes."""
    try:
        ts = datetime.fromisoformat(str(raw_ts).replace("Z", "+00:00"))
    except Exception:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc)


def estimate_hours_since_move(
    conn: sqlite3.Connection,
    market_id: str,
    outcome_name: str,
    old_price: float,
    now_utc: datetime,
) -> float:
    """
    Estimate signal recency by finding the first timestamp in the last 24h
    where the absolute move from the anchor price crosses the threshold.
    """
    rows = conn.execute(
        """
        SELECT price, timestamp FROM price_history
        WHERE market_id=? AND outcome_name=? AND timestamp >= ?
        ORDER BY timestamp ASC
        """,
        (market_id, outcome_name, (now_utc - timedelta(hours=24)).isoformat()),
    ).fetchall()

    if not rows:
        return 24.0

    first_cross_ts: Optional[datetime] = None
    for price, ts_raw in rows:
        ts = _parse_db_timestamp(ts_raw)
        if ts is None:
            continue
        if abs((float(price) - old_price) * 100.0) >= PRICE_MOVE_THRESHOLD:
            first_cross_ts = ts
            break

    if first_cross_ts is None:
        # Fallback to the freshest sample age if no threshold cross could be resolved.
        latest_ts = None
        for _, ts_raw in reversed(rows):
            latest_ts = _parse_db_timestamp(ts_raw)
            if latest_ts is not None:
                break
        if latest_ts is None:
            return 24.0
        return max(0.0, (now_utc - latest_ts).total_seconds() / 3600.0)

    return max(0.0, (now_utc - first_cross_ts).total_seconds() / 3600.0)


# ── Compute 24h delta ─────────────────────────────────────────────────────────

def get_24h_delta(
    conn: sqlite3.Connection,
    market_id: str,
    outcome_name: str,
) -> Tuple[Optional[float], Optional[float], Optional[datetime]]:
    now_utc = datetime.now(timezone.utc)
    cutoff = (now_utc - timedelta(hours=24)).isoformat()

    row = conn.execute(
        "SELECT current_price FROM outcomes WHERE market_id=? AND outcome_name=?",
        (market_id, outcome_name)
    ).fetchone()
    if not row:
        return None, None, None
    current_price = row[0]

    old_row = conn.execute("""
        SELECT price, timestamp FROM price_history
        WHERE market_id=? AND outcome_name=? AND timestamp < ?
        ORDER BY timestamp DESC LIMIT 1
    """, (market_id, outcome_name, cutoff)).fetchone()

    if old_row:
        old_ts = _parse_db_timestamp(old_row[1])
        if old_ts is None:
            return None, None, None
        return old_row[0], current_price, old_ts

    # Cold-start path: no 24h-old data exists yet. We allow a fallback anchor
    # only when the overall history age is old enough to be meaningful.
    snap = conn.execute("""
        SELECT price, timestamp FROM price_history
        WHERE market_id=? AND outcome_name=?
        ORDER BY timestamp ASC LIMIT 1
    """, (market_id, outcome_name)).fetchone()
    if not snap:
        return None, None, None

    snap_ts = _parse_db_timestamp(snap[1])
    if snap_ts is None:
        return None, None, None

    history_age_hours = (now_utc - snap_ts).total_seconds() / 3600.0
    if history_age_hours < MIN_HISTORY_HOURS_FOR_SIGNAL:
        logger.debug(
            "SKIP [insufficient_history]: market=%s outcome=%s age=%.2fh (< %.2fh)",
            market_id,
            outcome_name,
            history_age_hours,
            MIN_HISTORY_HOURS_FOR_SIGNAL,
        )
        return None, None, None

    return snap[0], current_price, snap_ts


# ── Edge score ────────────────────────────────────────────────────────────────

def compute_edge_score(
    prob_change_pp: float,
    hours_since_move: float = 12.0,
    explained: bool = False,
    direction_logic: str = "",
    instrument_quality: float = 1.0,
) -> float:
    base = abs(prob_change_pp) / 5.0
    recency = 1.5 if hours_since_move <= 6 else (1.2 if hours_since_move <= 12 else 1.0)
    confidence = 0.5 if str(direction_logic).strip().lower() == "case_by_case" else 1.0
    return round(base * recency * confidence * instrument_quality, 3)


def compute_instrument_quality(theme: str, correlation_quality: float) -> float:
    """
    Blend a static per-theme correlation_quality with the theme's rolling
    historical win rate to produce a multiplier for the edge score.

        history_factor     = max(0.1, rolling_win_rate)   (1.0 if insufficient data)
        instrument_quality = BASE_WEIGHT*correlation_quality
                             + HISTORY_WEIGHT*history_factor

    A theme with a poor track record (low win rate) or a loose proxy mapping
    (low correlation_quality) produces a lower multiplier, discounting its
    edge score so fewer of its signals clear MIN_EDGE_SCORE.
    """
    # Local import to avoid a circular import at module load time
    # (trade_executor imports from config/detect are independent, but this
    # keeps the dependency lazy and safe).
    try:
        from trade_executor import compute_theme_win_rate
        win_rate = compute_theme_win_rate(theme)
    except Exception as e:
        logger.warning(f"Could not compute theme win rate for '{theme}': {e}")
        win_rate = None

    history_factor = 1.0 if win_rate is None else max(0.1, win_rate)

    quality = (
        INSTRUMENT_QUALITY_BASE_WEIGHT * float(correlation_quality)
        + INSTRUMENT_QUALITY_HISTORY_WEIGHT * history_factor
    )
    return round(quality, 4)


def run_signal_detection() -> List[Dict]:
    """
    Scan all active markets for 24h probability moves above threshold.
    Each signal includes theme, trade_eligible, and correlated_instrument.
    Non-tradable signals are included in the output for logging but will
    never reach trade_executor (filtered by select_best_signal).
    """
    logger.info("=== Running signal detection (v3 — economic relevance filter) ===")
    conn = sqlite3.connect(DB_PATH)

    now_utc = datetime.now(timezone.utc)

    markets = conn.execute(
        "SELECT id, question FROM markets WHERE active=1"
    ).fetchall()

    signals      = []
    n_eligible   = 0
    n_blocked    = 0

    for market_id, question in markets:
        outcomes = conn.execute(
            "SELECT outcome_name FROM outcomes WHERE market_id=?", (market_id,)
        ).fetchall()

        for (outcome_name,) in outcomes:
            old_price, new_price, anchor_ts = get_24h_delta(conn, market_id, outcome_name)
            if old_price is None or new_price is None:
                continue

            # Ignore near-resolved contracts where directional equity edge is usually exhausted.
            if new_price < NEAR_RESOLVED_PROB_LOW or new_price > NEAR_RESOLVED_PROB_HIGH:
                continue

            change_pp = (new_price - old_price) * 100.0
            if abs(change_pp) < PRICE_MOVE_THRESHOLD:
                continue

            hours_since_move = estimate_hours_since_move(
                conn,
                market_id,
                outcome_name,
                old_price,
                now_utc,
            )

            theme, trade_eligible, instrument = classify_signal(question)
            direction_logic = direction_logic_for_theme(theme)
            outcome_sentiment = infer_outcome_sentiment(question, outcome_name, direction_logic)
            correlation_quality = correlation_quality_for_theme(theme)
            instrument_quality = compute_instrument_quality(theme, correlation_quality)
            edge_score = compute_edge_score(
                change_pp,
                hours_since_move=hours_since_move,
                explained=False,
                direction_logic=direction_logic,
                instrument_quality=instrument_quality,
            )

            # Quality floor: discount-adjusted edges below MIN_EDGE_SCORE are
            # not trade-eligible (still logged to signals.csv for audit).
            if trade_eligible and edge_score < MIN_EDGE_SCORE:
                trade_eligible = False
                logger.info(
                    "SIGNAL [QUALITY_FILTERED]: %s [%s] theme=%s "
                    "adjusted_edge=%.2f < MIN_EDGE_SCORE=%.2f (instr_quality=%.2f)",
                    question[:50],
                    outcome_name,
                    theme,
                    edge_score,
                    MIN_EDGE_SCORE,
                    instrument_quality,
                )

            signal = {
                "market_id":            market_id,
                "market_name":          question,
                "outcome":              outcome_name,
                "old_prob":             round(old_price * 100, 2),
                "new_prob":             round(new_price * 100, 2),
                "change_pp":            round(change_pp, 2),
                "correlated_instrument": instrument,
                "theme":                theme,
                "trade_eligible":       trade_eligible,
                "edge_score":           edge_score,
                "direction_logic":      direction_logic,
                "outcome_sentiment":    outcome_sentiment,
                "explained":            False,
                "news_summary":         "",
                "news_check_method":    "unverified",
                "hours_since_move":     round(hours_since_move, 2),
            }
            signals.append(signal)

            if trade_eligible:
                n_eligible += 1
                anchor_str = anchor_ts.isoformat() if anchor_ts else "n/a"
                logger.info(
                    f"SIGNAL [TRADABLE]: {question[:60]} [{outcome_name}] "
                    f"{old_price*100:.1f}%→{new_price*100:.1f}% ({change_pp:+.1f}pp) "
                    f"→ {instrument} [{theme}] | age={hours_since_move:.2f}h anchor={anchor_str}"
                )
            else:
                n_blocked += 1
                logger.debug(
                    f"SIGNAL [NON-TRADABLE]: {question[:60]} [{outcome_name}] "
                    f"({change_pp:+.1f}pp) [theme={theme}] age={hours_since_move:.2f}h"
                )

    conn.close()
    logger.info(
        f"Signal detection complete. {len(signals)} total | "
        f"{n_eligible} tradable | {n_blocked} non-tradable (logged only)"
    )
    return signals


def append_signals_to_csv(signals: List[Dict]):
    """Append signals to signals.csv. Includes trade_eligible column."""
    if not signals:
        return
    now = datetime.now(timezone.utc).isoformat()
    with open(SIGNALS_CSV, "a", newline="") as f:
        writer = csv.writer(f)
        for s in signals:
            writer.writerow([
                now,
                s["market_id"],
                s["market_name"],
                s["outcome"],
                s["old_prob"],
                s["new_prob"],
                s["change_pp"],
                s["correlated_instrument"],
                s["edge_score"],
                int(s["explained"]),
                s["news_summary"],
                s.get("news_check_method", "unverified"),
                s.get("theme", "none"),
                int(s.get("trade_eligible", False)),
            ])
    logger.info(f"Appended {len(signals)} signals to {SIGNALS_CSV}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    sigs = run_signal_detection()
    tradable = [s for s in sigs if s["trade_eligible"]]
    non_tradable = [s for s in sigs if not s["trade_eligible"]]
    print(f"\nTotal signals:    {len(sigs)}")
    print(f"Tradable:         {len(tradable)}")
    print(f"Non-tradable:     {len(non_tradable)}")
    print("\nTop 5 tradable signals:")
    for s in sorted(tradable, key=lambda x: x["edge_score"], reverse=True)[:5]:
        print(f"  [{s['theme']:22s}] {s['market_name'][:55]:55s} → {s['correlated_instrument']:5s} edge={s['edge_score']:.2f}")
    print("\nSample non-tradable (first 5):")
    for s in non_tradable[:5]:
        print(f"  [none] {s['market_name'][:70]}")
