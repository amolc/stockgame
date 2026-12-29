"""Short social copy for the strategy cards."""

from __future__ import annotations

from trading.strategy_catalog import get_strategy
from trading.views import _collect_strategy_stats

HOOKS = {
    "stddev": (
        "Mean reversion without the guesswork. Price snaps back to VWAP; "
        "the regression channel does the rest."
    ),
    "renko": (
        "Most traders drown in noise. Renko bricks filter it out, and the "
        "higher-timeframe VWAP keeps the trend honest."
    ),
    "multitime": (
        "One strategy, seven playbooks. The regime router switches between "
        "trend, squeeze, mean reversion and momentum."
    ),
}


def caption_for(slug: str) -> str:
    strategy = get_strategy(slug)
    if strategy is None:
        raise ValueError(f"Unknown strategy: {slug}")
    stats = _collect_strategy_stats([strategy])[strategy.slug]
    hook = HOOKS.get(strategy.slug) or strategy.tagline
    url = f"https://www.quantbots.co/strategies/{strategy.slug}/"
    return (
        f"{hook}\n\n"
        f"{stats.get('trades', 0)} live trades · {stats.get('win_rate', 0):.1f}% win rate · "
        f"${stats.get('realized', 0):,.2f} realised.\n\n"
        f"Every entry and exit graded in public:\n{url}\n\n"
        "#quant #crypto #trading"
    )
