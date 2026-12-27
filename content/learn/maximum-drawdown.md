---
title: "Maximum drawdown explained"
description: "How to calculate peak-to-trough drawdown and why it matters more than headline return."
excerpt: "Drawdown tells you how bad the bad stretch felt. It drives position sizing and survival."
date: 2026-12-16
category: Risk Metrics
read_time: 3 min read
faq_q1: "What is maximum drawdown?"
faq_a1: "Maximum drawdown is the largest peak-to-trough decline in an equity curve or cumulative P/L series. It is usually reported in currency or percentage terms."
faq_q2: "Why does max drawdown matter for position sizing?"
faq_a2: "A strategy's drawdown determines how much capital allocation it can safely receive. If you would abandon a strategy after a 20% drawdown, size it so you are prepared for 30%."
---

## Definition

Maximum drawdown tracks the running peak of cumulative P/L and measures the largest fall from that peak to a later trough:

`max_drawdown = max(peak − current)`

## Why it matters

Returns tell you what a strategy made; drawdown tells you what you might have to endure to get it. Many strategies are abandoned at the worst possible moment because the position was sized without reference to historical drawdowns.

## Limitations

- The future maximum drawdown can exceed the historical one.
- Open-position unrealised losses are not always included in a closed-trade drawdown.
- Combining strategies with low correlation can reduce portfolio drawdown even if each strategy has its own drawdowns.

Always look at the drawdown on the same timeframe and sample size as the return you are comparing.
