"""Public strategy catalogue shared by the hub, detail pages, and app links.

A public *strategy* is the algorithm (StdDev, Renko, Multi-Timeframe, ...),
not a trading account. One strategy may run on several accounts and one
account may run several strategies (bots). Views aggregate bot and trade
stats by the strategy types listed here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Strategy:
    slug: str
    name: str
    short_name: str
    tagline: str
    description: str
    timeframe: str
    icon: str
    accent: str
    strategy_types: tuple[str, ...]
    has_lab: bool = False
    indicators: tuple[str, ...] = ()
    entry_long: tuple[str, ...] = ()
    entry_short: tuple[str, ...] = ()
    exits: tuple[str, ...] = ()
    risk: tuple[str, ...] = ()
    params: tuple[tuple[str, str], ...] = ()
    aliases: tuple[str, ...] = ()


STRATEGIES: tuple[Strategy, ...] = (
    Strategy(
        slug="stddev",
        name="Ai Standard Deviation Regression",
        short_name="Ai StdDev Regression",
        tagline="VWAP-anchored regression channel mean reversion with slope and volatility guards.",
        description=(
            "Trades a VWAP-anchored linear-regression channel. Entries trigger when price "
            "crosses the rolling VWAP in the direction of the channel slope, with next-bar "
            "confirmation and optional trend filters. Exits combine VWAP flips, slope decay "
            "and a volatility-scaled profit guard."
        ),
        timeframe="3m / 5m / 15m",
        icon="fa-ruler-combined",
        accent="#facc15",
        strategy_types=("stddev",),
        has_lab=True,
        indicators=(
            "VWAP regression middle with ±1σ, ±2σ and ±3σ bands",
            "Rolling VWAP entry (21) and exit (9)",
            "Regression slope angle over a 50-bar lookback",
            "Higher-timeframe VWAP (1h)",
            "Optional ADX(14) trend filter",
            "ATR and 15-day average-move volatility floor",
        ),
        entry_long=(
            "Regression slope is positive and at or above the minimum angle",
            "Green candle closes above the entry VWAP (with optional next-bar confirmation)",
            "Optional filters: ADX > 20, VWAP deadband or band-cross mode",
            "Price above the higher-timeframe VWAP when the HTF filter is enabled",
        ),
        entry_short=(
            "Regression slope is negative and at or below the minimum angle",
            "Red candle closes below the entry VWAP (with optional next-bar confirmation)",
            "Mirror of the ADX, deadband and band-cross filters",
            "Price below the higher-timeframe VWAP when the HTF filter is enabled",
        ),
        exits=(
            "Opposite VWAP cross or slope-flip exit gate",
            "Slope decay during the trade",
            "Profit guard: arm at 1σ favourable, give back 0.5σ from the peak",
            "Hard catastrophe stop and stored SL/TP enforcement",
            "Volatility stop floored at 35% of the 15-day average daily move",
        ),
        risk=(
            "Default catastrophe stop: 2.5σ from entry",
            "Default profit arm: 1.0σ; give-back: 0.5σ",
            "20% volatility stop with a minimum stop-distance floor",
            "One position per symbol per bot; intrabar trailing off by default",
        ),
        params=(
            ("chunk_size", "Candles in each regression fit (default 500)"),
            ("deviation_factor", "Band width in σ (default 1.4)"),
            ("min_degree", "Minimum slope angle in degrees (default 45)"),
            ("slope_lookback", "Bars used to measure close slope (default 50)"),
            ("stop_loss_sigma", "Wide catastrophe stop distance in σ (default 2.5)"),
            ("profit_arm_sigma", "Favourable move before the trail arms (default 1.0σ)"),
            ("profit_giveback_sigma", "Distance trailed behind the peak (default 0.5σ)"),
            ("slope_decay_deg", "Slope decay exit threshold (default 20°)"),
            ("exit_trend_gate", "0 off, 1 flip, 2 decay, 3 min angle, 4 cut losers, 5 VWAP exit off"),
            ("use_adx / adx_threshold", "Optional ADX(14) trend filter (default threshold 20)"),
            ("entry_buffer_sigma", "VWAP deadband to skip flat chop"),
            ("band_cross_sigma", "Band-crossover entry mode"),
        ),
    ),
    Strategy(
        slug="renko",
        name="Ai Renko + HTF VWAP",
        short_name="Ai Renko",
        tagline="Brick-based trend following, filtered by higher-timeframe VWAP.",
        description=(
            "Resamples price into causal Renko bricks sized from median true range, so noise "
            "below the brick threshold is ignored. Trades with a brick streak when price is "
            "aligned with the higher-timeframe VWAP, then exits on a brick flip, hard brick "
            "stop or trailed profit guard."
        ),
        timeframe="3m entries • 15m HTF VWAP",
        icon="fa-cubes",
        accent="#22d3ee",
        strategy_types=("renko",),
        indicators=(
            "Causal Renko bricks (median true range × brick multiplier)",
            "Renko direction and brick streak",
            "Rolling entry VWAP (18) and higher-timeframe VWAP (15m, 18)",
            "ATR(14) on the Renko timeframe",
            "Heikin-Ashi smoothed execution series",
        ),
        entry_long=(
            "At least 2 consecutive green bricks",
            "Close is above the higher-timeframe VWAP",
            "Candle crosses above the entry VWAP",
            "Optional anti-chase limit: enter only within N bricks of HTF VWAP",
        ),
        entry_short=(
            "At least 2 consecutive red bricks",
            "Close is below the higher-timeframe VWAP",
            "Candle crosses below the entry VWAP",
            "Mirror of the anti-chase filter",
        ),
        exits=(
            "Opposite brick flip for at least 2 bricks",
            "Hard brick stop (default 2 bricks)",
            "Profit guard: arm 2 bricks, give back 1 brick",
            "Optional breakeven exit after a wait period",
            "Optional ATR-based stop loss and take profit",
        ),
        risk=(
            "Default hard stop: 2.0 brick sizes",
            "Default profit arm: 2.0 bricks; give-back: 1.0 brick",
            "Brick size is volatility-adaptive (median true range × 2)",
            "Completed bars only; Renko state is assigned causally",
        ),
        params=(
            ("renko_timeframe", "Brick timeframe (default 3min)"),
            ("brick_multiplier", "Median true range multiplier (default 2.0)"),
            ("entry_bricks / exit_bricks", "Streak required to enter / exit (default 2 / 2)"),
            ("htf_vwap_timeframe / window", "Higher-timeframe VWAP (default 15min, 18)"),
            ("entry_vwap_window", "Entry VWAP rolling window (default 18)"),
            ("stop_loss_bricks", "Hard brick stop distance (default 2.0)"),
            ("profit_arm_bricks / profit_giveback_bricks", "Trail arm and give-back (default 2.0 / 1.0)"),
            ("breakeven_wait_min / breakeven_min_bricks", "Optional breakeven exit"),
            ("tp_atr_mult / sl_atr_mult", "Optional ATR stop / target (0 = off)"),
            ("max_entry_dist_bricks", "Anti-chase distance filter (0 = off)"),
        ),
    ),
    Strategy(
        slug="multitime",
        name="Ai Multi-Timeframe Trend",
        short_name="Ai Multi-Timeframe",
        tagline="Seven research ideas (A–G) routed by market regime.",
        description=(
            "A multi-strategy engine implementing the seven ideas in the research spec: trend "
            "continuation, Bollinger mean reversion, squeeze breakout, VWAP reversion, momentum "
            "acceleration, Donchian breakout and Stochastic-RSI exhaustion. Auto mode routes each "
            "bar by volatility regime, with optional higher-timeframe and ATR R-target filters."
        ),
        timeframe="15m primary • multi-timeframe context",
        icon="fa-diagram-project",
        accent="#a78bfa",
        strategy_types=("multi_timeframe",),
        indicators=(
            "EMA 9/21/50 and higher-timeframe EMA 21/50",
            "ADX(14), RSI(14), RSI(7) and ATR(14)",
            "Bollinger Bands(20, 2) and Keltner Channels(1.5 ATR)",
            "Donchian(20), VWAP(20), MACD(12, 26, 9)",
            "ROC(5) and Stochastic RSI(14, 3, 3)",
        ),
        entry_long=(
            "Trend regime (ADX > 20): EMA9 > EMA21 > EMA50, RSI 52–70, HTF EMA21 > EMA50",
            "Squeeze regime: Bollinger inside Keltner then Donchian breakout with rising ADX",
            "Range regime: Bollinger / VWAP / Stochastic-RSI reversion with ADX < 20",
            "Modes A–G can be selected individually or left on auto",
        ),
        entry_short=(
            "Mirror of each long condition (EMA9 < EMA21 < EMA50, RSI 30–48, HTF down)",
            "Squeeze breakdown below the Donchian low with rising ADX",
            "Range-regime exhaustion reversals at the upper bands",
        ),
        exits=(
            "Opposite signal or EMA9/EMA21 cross",
            "Initial stop: 1.5 × ATR(14) fixed at entry",
            "Trailing stop: 2.0 × ATR from the most favourable price",
            "Maximum holding period (default 24 bars)",
            "Optional ATR R-target exit",
        ),
        risk=(
            "Default initial stop: 1.5 × ATR(14)",
            "Default trail: 2.0 × ATR from the best price",
            "Maximum hold: 24 bars",
            "Completed bars only; no look-ahead from unconformed signals",
        ),
        params=(
            ("mtf_mode", "auto or a single idea A–G"),
            ("ema_fast / ema_medium / ema_slow", "Trend EMAs (default 9 / 21 / 50)"),
            ("adx_period / adx_trend / adx_range", "Trend and range thresholds (default 14 / 20 / 20)"),
            ("rsi_long_low / rsi_long_high", "RSI entry band for longs (default 52–70)"),
            ("sl_atr_mult / trail_atr_mult", "Stops in ATR (default 1.5 / 2.0)"),
            ("htf_timeframe / use_htf_filter", "Higher-timeframe context (default 1h)"),
            ("tp_r", "ATR R-target (0 = off)"),
            ("max_hold_bars", "Maximum bars in a trade (default 24)"),
            ("bb_len / bb_std / kc_mult", "Squeeze indicators (default 20 / 2.0 / 1.5)"),
            ("donchian_len / squeeze_bars", "Breakout lookback (default 20 / 3)"),
            ("vwap_window / vwap_dev", "VWAP reversion (default 20 / 2.0)"),
        ),
        aliases=("multi_timeframe", "multi-timeframe"),
    ),
    Strategy(
        slug="ema",
        name="EMA Pullback & Trailing SL",
        short_name="EMA Pullback",
        tagline="Red-to-green pullback to a rising EMA in a confirmed trend.",
        description=(
            "Waits for a pullback candle to touch the slow EMA during a confirmed trend, then "
            "enters on the reversal candle and exits on a candle-structure trailing stop. "
            "Designed as the baseline intraday trend strategy."
        ),
        timeframe="3m / 15m",
        icon="fa-wave-square",
        accent="#38bdf8",
        strategy_types=("ema",),
        has_lab=True,
        indicators=(
            "Fast EMA (default 20), Slow EMA (default 50), Very Slow EMA (default 50)",
            "EMA volatility bands (±0.5σ and ±1.0σ)",
            "RSI(14)",
        ),
        entry_long=(
            "Close is above the Very Slow EMA (uptrend)",
            "Previous candle is red and the latest candle is green",
            "Candle touches the Slow EMA and closes above it",
        ),
        entry_short=(
            "Close is below the Very Slow EMA (downtrend)",
            "Previous candle is green and the latest candle is red",
            "Candle touches the Slow EMA and closes below it",
        ),
        exits=(
            "Trailing stop: red close below the 2nd-last green close (long)",
            "Trailing stop: green close above the 2nd-last red close (short)",
        ),
        risk=(
            "Trailing stop follows candle structure rather than a fixed distance",
            "One position per symbol per bot",
            "Intended for liquid intraday symbols",
        ),
        params=(
            ("fast_ema_period", "Fast EMA span (default 20)"),
            ("slow_ema_period", "Slow EMA span (default 50)"),
            ("vslow_ema_period", "Trend filter EMA span (default 50)"),
        ),
    ),
    Strategy(
        slug="vwap",
        name="VWAP Spread",
        short_name="VWAP Spread",
        tagline="Gaussian-smoothed VWAP spread extrema with regression bands.",
        description=(
            "Tracks the spread between price and a rolling VWAP through a Gaussian filter, "
            "locates local spread extrema and enters when price closes back outside a "
            "linear-regression channel. Long-only by default with an optional long+short mode."
        ),
        timeframe="3m / 15m",
        icon="fa-chart-area",
        accent="#c084fc",
        strategy_types=("vwap", "vwap_both"),
        has_lab=True,
        indicators=(
            "Rolling VWAP (default 21)",
            "Gaussian-smoothed VWAP spread (σ=4)",
            "Local spread extrema (cmin / cmax)",
            "Linear regression channel (±0.3σ bands)",
        ),
        entry_long=(
            "cmin < 0 on the Gaussian-smoothed spread",
            "Close below the lower regression band",
        ),
        entry_short=(
            "Long + Short mode only: cmax > 0 and close above the upper band",
        ),
        exits=(
            "Take profit: close moves entry + TP% (default 1.0%)",
            "Stop loss: close moves entry - SL% (default 0.3%)",
        ),
        risk=(
            "Fixed percentage TP and SL per trade",
            "Long-only by default; short side must be enabled explicitly",
            "One position per symbol per bot",
        ),
        params=(
            ("vwap_window", "Rolling VWAP window (default 21)"),
            ("deviation_factor", "Regression band width in σ (default 0.3)"),
            ("tp_pct", "Take-profit percentage (default 1.0%)"),
            ("sl_pct", "Stop-loss percentage (default 0.3%)"),
            ("mode", "Long only (vwap) or Long + Short (vwap_both)"),
        ),
        aliases=("vwap_both",),
    ),
)

_BY_SLUG: dict[str, Strategy] = {strategy.slug: strategy for strategy in STRATEGIES}
_ALIASES: dict[str, str] = {
    alias: strategy.slug
    for strategy in STRATEGIES
    for alias in strategy.aliases
}
_TYPE_TO_SLUG: dict[str, str] = {
    strategy_type: strategy.slug
    for strategy in STRATEGIES
    for strategy_type in strategy.strategy_types
}


def all_strategies() -> tuple[Strategy, ...]:
    return STRATEGIES


def get_strategy(slug: Optional[str]) -> Optional[Strategy]:
    """Resolve a canonical or alias slug to a public strategy."""
    key = (slug or "").strip().lower().replace(" ", "-")
    key = _ALIASES.get(key, key)
    return _BY_SLUG.get(key)


def canonical_strategy_slug(slug: Optional[str]) -> Optional[str]:
    strategy = get_strategy(slug)
    return strategy.slug if strategy else None


def strategy_slug_for_type(strategy_type: Optional[str]) -> Optional[str]:
    return _TYPE_TO_SLUG.get((strategy_type or "").strip().lower())


def strategy_for_type(strategy_type: Optional[str]) -> Optional[Strategy]:
    slug = strategy_slug_for_type(strategy_type)
    return _BY_SLUG.get(slug) if slug else None


def strategy_types_for_slug(slug: Optional[str]) -> tuple[str, ...]:
    strategy = get_strategy(slug)
    return strategy.strategy_types if strategy else ()
