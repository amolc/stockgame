---
title: "ATR: Average True Range"
description: "How ATR measures volatility and how our strategies use it for stops and targets."
excerpt: "ATR turns volatility into a usable distance. It is the backbone of our stop and target sizing."
date: 2026-12-14
category: Technical Indicators
read_time: 4 min read
faq_q1: "What does ATR measure?"
faq_a1: "Average True Range measures the average size of a candle including gaps, using the greatest of high-low, high-previous close and low-previous close."
faq_q2: "How is ATR used in QuantBots strategies?"
faq_a2: "Multi-Timeframe uses 1.5×ATR initial stops and 2.0×ATR trailing stops. Renko uses ATR on the brick timeframe for optional stops and targets."
---

## Definition

True range for a candle is the largest of:

- high minus low
- absolute high minus previous close
- absolute low minus previous close

ATR is a smoothed average of true range, typically over 14 bars.

## Why traders use it

A fixed percentage stop behaves very differently in calm and volatile markets. An ATR stop scales with volatility: wider when candles are large, tighter when they are quiet. That keeps the stop outside normal noise.

## Our usage

- **Multi-Timeframe:** 1.5×ATR initial stop, 2.0×ATR trailing stop, optional ATR R-target.
- **Renko:** ATR on the Renko timeframe for optional stop/target multiples; the hard brick stop remains the primary guard.
- **StdDev:** volatility floors and 20% volatility stops prevent tiny stops on quiet instruments.

Remember: ATR is a compass, not a guarantee. Gaps can move through any ATR-based stop.
