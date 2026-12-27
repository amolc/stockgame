---
title: "How we report live proof, Sharpe, Sortino and drawdown"
description: "What the numbers on QuantBots.co mean, how they are calculated, and what they hide."
excerpt: "Proof means showing the method too. Here is how our live and backtest metrics are built."
date: 2026-11-28
category: Guides
read_time: 5 min read
author: QuantBots Research
---

## Separate live from backtest

A backtest answers “what would have happened under assumptions?”. Live proof answers “what happened in connected accounts?”. We show both and never blend them into one headline number.

Strategy pages aggregate closed trades across the source portfolios that run a strategy. Account detail pages show the portfolio's own trade ledger, open positions and signal stream.

## The metrics

- **Net P/L:** realised profit and loss on closed trades after configured fees.
- **Win rate:** winning closed trades divided by all closed trades.
- **Sharpe ratio:** average daily return divided by daily return volatility, annualised for a 365-day crypto market.
- **Sortino ratio:** like Sharpe, but only penalises downside volatility.
- **Maximum drawdown:** largest peak-to-trough decline in the cumulative P/L series.
- **Profit factor:** gross profit divided by gross loss.

When a metric is unavailable we show `--` instead of filling in a flattering estimate.

## What the numbers hide

Slippage, partial fills and sudden gaps are difficult to model perfectly. Paper and demo fills may be better than live fills. Survivorship bias can creep into strategy research if weak variants are silently removed. Our methodology page documents the assumptions; when a number looks exciting, read the assumptions before believing it.

## A note on position sizing

Percentage returns depend on equity allocated. Compare strategies on risk-adjusted metrics and drawdown, not raw dollar P/L from a single lucky week. Start small, verify execution, and scale slowly.
