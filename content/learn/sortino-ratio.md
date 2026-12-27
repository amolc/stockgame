---
title: "Sortino ratio vs Sharpe ratio"
description: "Why downside deviation matters and how to read the Sortino ratio."
excerpt: "Sortino focuses on harmful volatility — downside moves — instead of penalising upside surprises."
date: 2026-12-17
category: Risk Metrics
read_time: 3 min read
faq_q1: "What is the difference between Sharpe and Sortino?"
faq_a1: "Sharpe divides return by total volatility, including positive volatility. Sortino divides return by downside deviation, which only counts negative return days."
faq_q2: "Which is better for asymmetric strategies?"
faq_a2: "For strategies with large occasional gains, Sortino can be more informative because upside volatility is not treated as risk. Compare both with drawdown."
---

## The downside-only lens

Sortino uses the same numerator as Sharpe — average return — but replaces total standard deviation with downside deviation:

`Sortino = mean(daily return) / downside deviation × √365`

Downside deviation only penalises returns below zero. A strategy that makes large, volatile gains on winning days is not punished for those gains.

## When to use it

- Trend-following and breakout strategies often have positive skew: many small losses and a few big wins. Sortino can reflect that better than Sharpe.
- For market-neutral or mean-reversion strategies, Sharpe often remains the cleaner first comparison.

## Watch out

Sortino can look very high when a sample contains few negative days. Pair it with maximum drawdown and a realistic trade count.
