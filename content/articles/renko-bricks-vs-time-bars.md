---
title: "Renko bricks vs time bars: filtering noise in intraday trends"
description: "Why Renko bricks can make trend-following cleaner, and the hidden costs of brick sizing and late entries."
excerpt: "Renko ignores time and focuses on price movement. Here is what that buys you — and what it costs."
date: 2026-12-15
category: Research
read_time: 6 min read
author: QuantBots Research
---

## Time bars vs price bricks

Most intraday strategies evaluate every 3-minute or 15-minute candle, whether or not anything meaningful happened. A Renko chart instead creates a new brick only after price moves by a fixed threshold. Small oscillations below that threshold disappear.

At QuantBots.co we build Renko bricks causally from median true range: the brick size adapts to recent volatility, and bricks are only confirmed after the relevant bucket closes. That avoids the classic mistake of redrawing bricks using future prices.

## The filter: higher-timeframe VWAP

A brick streak tells us direction, not context. Our Renko strategy requires price to be on the correct side of a higher-timeframe VWAP before taking a trade. Longs need green bricks and price above the HTF VWAP; shorts need red bricks and price below it. An optional anti-chase filter blocks entries that are already too far from the HTF VWAP.

## What Renko costs you

- **Late entries.** Waiting for two bricks means you never catch the first move. That is the price of confirmation.
- **Brick sensitivity.** A larger multiplier reduces whipsaw but delays signals; a smaller one reacts faster and trades more often.
- **Hard stops still matter.** Renko brick stops are not immune to gaps. We combine brick stops with optional ATR stops and a trailed profit guard.

## Reading the dashboard

The Renko strategy page shows live aggregate P/L, win rate, Sharpe and Sortino, plus a trade calendar. The portfolio detail gives you the executed-trades replay, open positions and the signal stream. Use the analysis lab or bot backtest chart to compare brick multipliers before choosing a configuration.

No strategy is right for every regime. Treat Renko as one tool in a diversified portfolio, and size positions so a losing streak is survivable.
