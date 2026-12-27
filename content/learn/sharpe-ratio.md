---
title: "What is the Sharpe ratio?"
description: "A plain-English explanation of the Sharpe ratio, how it is annualised in crypto, and when it misleads."
excerpt: "Sharpe measures return per unit of volatility. It is useful, but only when you know what it hides."
date: 2026-12-18
category: Risk Metrics
read_time: 4 min read
faq_q1: "What is a good Sharpe ratio?"
faq_a1: "There is no universal threshold, but many systematic traders look for out-of-sample Sharpe above 1.5 to 2.0 for a diversified portfolio. A high Sharpe on a short sample or a backtest alone should be treated with scepticism."
faq_q2: "How do you annualise Sharpe for crypto?"
faq_a2: "We compute daily portfolio returns and multiply the daily ratio by the square root of 365, because crypto trades every day. Annualising minute-bar Sharpe with a naive bars-per-year multiplier overstates the ratio."
---

## Definition

The Sharpe ratio divides average excess return by the standard deviation of returns:

`Sharpe = mean(daily return) / stdev(daily return) × √365`

The higher the ratio, the more return the strategy produced for each unit of volatility it experienced.

## Why daily returns?

Annualising intraday returns with a huge square-root factor assumes independent returns and ignores autocorrelation. QuantBots.co computes Sharpe from daily marked-to-market returns, including realised P/L and costs, and uses the crypto calendar for annualisation.

## Where it misleads

- **Upside volatility counts against you.** A strategy with big winning days can show a mediocre Sharpe even if it is attractive.
- **Short samples are noisy.** A Sharpe of 3.0 over three weeks is not evidence of a durable edge.
- **Negative returns are confusing.** A ratio near zero can mean little edge rather than safety.

Use Sharpe alongside Sortino, maximum drawdown, profit factor and the trade sample size. No single number tells the whole story.
