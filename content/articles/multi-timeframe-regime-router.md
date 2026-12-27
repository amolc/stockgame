---
title: "Inside the Multi-Timeframe regime router"
description: "Seven research ideas (A–G) routed by volatility regime: trend, squeeze breakout and mean reversion."
excerpt: "Instead of forcing one strategy on every market, the Multi-Timeframe engine routes each bar by regime."
date: 2026-12-10
category: Research
read_time: 8 min read
author: QuantBots Research
---

## Why a router?

Markets alternate between trends, quiet ranges and volatility squeezes. A single moving-average crossover tends to struggle in ranges, while a mean-reversion system gets run over in a strong trend. The Multi-Timeframe strategy implements seven research ideas and selects between them using measurable regime conditions.

## The seven ideas

- **A — Trend continuation:** EMA 9/21/50 alignment, ADX above 20, RSI in a healthy band, higher-timeframe EMA confirmation.
- **B — Bollinger mean reversion:** price stretched outside the bands in a low-ADX range, entering on the close back inside.
- **C — Volatility squeeze breakout:** Bollinger Bands inside Keltner Channels, then a Donchian breakout with rising ADX.
- **D — VWAP deviation reversion:** price far from VWAP in a range regime, reverting toward the mean.
- **E — Momentum acceleration:** MACD/ROC acceleration with RSI confirmation and rising ADX.
- **F — Donchian breakout with ATR expansion:** a fresh Donchian high/low with expanding volatility.
- **G — Stochastic RSI exhaustion:** stretched short-term momentum reverting in a range.

## The regime router

In `auto` mode, the engine looks at recent squeeze conditions and ADX:

- Squeeze recently and ADX elevated → breakout ideas (C, F).
- ADX above the trend threshold → trend ideas (A, E).
- ADX below the range threshold → mean-reversion ideas (B, D, G).

Risk management is shared: a 1.5×ATR initial stop fixed at entry, a 2.0×ATR trailing stop from the best price, opposite-signal and EMA-cross exits, and a maximum holding period. Completed bars only; no look-ahead.

## The honest risks

A router adds parameters, and more parameters mean more ways to overfit. The defaults are deliberately simple and are validated on out-of-sample data before being promoted. If the market regime changes faster than the ADX window reacts, the router can be late. Review the live signal stream and drawdown, not just the headline return.

[Read our methodology](/methodology/) to see how backtests and live proof are calculated.
