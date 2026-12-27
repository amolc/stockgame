---
title: "Backtesting and overfitting: how not to fool yourself"
description: "A checklist for separating a real edge from a curve-fit backtest."
excerpt: "More parameters can always improve a backtest. Out-of-sample discipline is what makes it useful."
date: 2026-12-08
category: Research
read_time: 5 min read
faq_q1: "What is overfitting in trading?"
faq_a1: "Overfitting is tuning a strategy so closely to historical data that it captures noise instead of a repeatable edge. It usually performs poorly out of sample."
faq_q2: "How do you reduce overfitting?"
faq_a2: "Keep parameter sets small, pre-declare a bounded search space, validate on out-of-sample data, include costs and slippage, and prefer robust parameter plateaus over single best values."
---

## The temptation

If you test enough stop distances, moving-average lengths and thresholds, one combination will look amazing. That is arithmetic, not alpha.

## Our rules

1. **Completed bars only.** Signals use information available at the decision timestamp.
2. **Next-bar execution.** Entries and exits happen no earlier than the next executable price unless a stored stop is touched.
3. **Costs included.** Fees are applied on every trade; slippage assumptions are documented.
4. **Bounded parameter search.** We do not sweep thousands of configurations and keep the best screenshot.
5. **Out-of-sample checks.** Ideas are validated on held-out periods before being promoted to live tracking.
6. **Show the drawdown.** A high return with a catastrophic drawdown is not a good strategy.

## Reading a backtest

Look at trade count, profit factor, maximum drawdown, average holding time and the distribution of P/L. A strategy with 18 trades over a few weeks has far less statistical power than one with several hundred trades across regimes. Even then, future markets can change.
