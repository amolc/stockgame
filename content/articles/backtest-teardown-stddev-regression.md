---
title: "Backtest teardown: Ai Standard Deviation Regression"
description: "How the StdDev Regression strategy works, what its backtest assumes, and where it can break in live markets."
excerpt: "A transparent look under the hood of our StdDev Regression channel: entries, exits, costs and the assumptions that matter."
date: 2026-12-20
category: Backtest Teardown
read_time: 7 min read
author: QuantBots Research
---

## The idea in one paragraph

Ai Standard Deviation Regression trades a VWAP-anchored linear regression channel. When price is stretched away from the rolling VWAP and the channel slope confirms direction, the strategy waits for a candle to close back through the entry VWAP. The hypothesis is that intraday moves tend to mean-revert toward the volume-weighted centre, while the slope filter keeps us out of the wrong side of a strong trend.

## What the engine actually does

1. **Fit the channel.** A rolling VWAP is computed, paired with ±1σ, ±2σ and ±3σ bands derived from the standard deviation of price minus VWAP.
2. **Measure the slope.** The close-price slope over a configurable lookback is converted into an angle in degrees.
3. **Wait for confirmation.** A long entry needs a positive slope above the minimum angle and a green candle closing above the entry VWAP. The short side mirrors it.
4. **Manage the risk.** Exits use opposite VWAP crosses, slope decay, a profit guard that arms at 1σ and gives back 0.5σ, and a wide catastrophe stop at 2.5σ. Stops are enforced from stored levels.

## Costs and fills

Backtests include the configured fee percentage and use completed bars only. No future candle highs or lows are used to decide an entry. Where a stored stop or target is touched, the exit is filled at that level with a configurable buffer assumption. Slippage is not modelled tick-by-tick; treat the reported edge as an upper bound until live fills confirm it.

## Where it can break

- **Chop around VWAP.** A low-angle, narrow channel produces repeated small losses. The optional ADX filter and VWAP deadband exist to skip those regimes.
- **Volatility shocks.** A ±2.5σ stop can still be gapped through in fast markets. Position sizing matters more than the stop symbol.
- **Symbol differences.** A 15-day average daily move floor prevents cent-sized stops on low-priced instruments, but every symbol still needs its own review.

## How we report it

Live and backtest numbers on the strategy page are separated. The live proof panel aggregates closed trades from connected accounts; the analysis lab runs a fresh backtest on Binance market data so you can inspect the assumptions yourself. Past performance is not a guarantee of future results.
