"""Short social copy for the strategy cards."""

from __future__ import annotations

from trading.strategy_catalog import get_strategy
from trading.views import _collect_strategy_stats

TITLES = {
    "stddev": "Ai Standard Deviation Bot",
    "renko": "Ai Renko Bot",
    "multitime": "Ai Multi-Timeframe Bot",
}

HOOKS = {
    "stddev": (
        "Mean reversion without the guesswork. Price snaps back to VWAP and "
        "the regression channel does the rest."
    ),
    "renko": (
        "Noise is the enemy. Renko bricks filter it out; the HTF VWAP keeps "
        "the trend honest."
    ),
    "multitime": (
        "One bot, seven playbooks. The regime router flips between trend, "
        "squeeze, mean reversion and momentum."
    ),
}

TAGS = {
    "stddev": "#quantbotsco #aistddevbot #quant #crypto #algotrading #tradingbot",
    "renko": "#quantbotsco #airenkobot #quant #crypto #algotrading #trendtrading",
    "multitime": "#quantbotsco #aimultitimebot #quant #crypto #algotrading #regimetrading",
}

_BOLD = str.maketrans("0123456789", "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗")


def _bold_numbers(value: str) -> str:
    return str(value).translate(_BOLD)


def caption_for(slug: str) -> str:
    strategy = get_strategy(slug)
    if strategy is None:
        raise ValueError(f"Unknown strategy: {slug}")
    stats = _collect_strategy_stats([strategy])[strategy.slug]
    title = TITLES.get(strategy.slug, strategy.name)
    hook = HOOKS.get(strategy.slug) or strategy.tagline
    tags = TAGS.get(strategy.slug, "#quantbotsco #quant #crypto #algotrading")
    url = f"https://www.quantbots.co/strategies/{strategy.slug}/"
    trades = _bold_numbers(f"{stats.get('trades', 0):,}")
    win = _bold_numbers(f"{stats.get('win_rate', 0):.1f}")
    realized = _bold_numbers(f"${stats.get('realized', 0):,.2f}")
    return (
        f"{title} — {hook}\n\n"
        f"{trades} trades · {win}% win · {realized} realised\n\n"
        f"Live trades: {url}\n\n"
        f"{tags}"
    )
