---
title: "VWAP: Volume-Weighted Average Price"
description: "What VWAP is, why intraday strategies anchor to it, and how rolling VWAP differs from session VWAP."
excerpt: "VWAP shows where volume actually traded. Our strategies use it as a mean, a filter and an execution reference."
date: 2026-12-12
category: Technical Indicators
read_time: 4 min read
faq_q1: "What is VWAP?"
faq_a1: "VWAP is the volume-weighted average price over a chosen window, calculated by summing typical price times volume and dividing by total volume."
faq_q2: "What is the difference between session VWAP and rolling VWAP?"
faq_a2: "Session VWAP resets at the start of the trading session and reflects the day's average. Rolling VWAP uses a fixed lookback window and moves continuously, which suits 24/7 crypto markets."
---

## Definition

`VWAP = Σ(typical price × volume) / Σ(volume)`

Typical price is usually `(high + low + close + open) / 4`. Large-volume trades pull VWAP toward them, making it a practical reference for where most business was done.

## How our strategies use it

- **StdDev Regression:** the middle of the standard-deviation channel is a rolling VWAP. Entries require a close through the entry VWAP in the slope direction.
- **Ai Renko + HTF VWAP:** higher-timeframe VWAP acts as a trend filter; longs need price above it.
- **VWAP Spread:** measures price minus VWAP, smooths the spread with a Gaussian filter, and looks for local extrema.

## Rolling vs session

Crypto trades 24/7, so a daily session reset is arbitrary. We prefer rolling VWAP windows (for example 18 or 21 bars) and explicitly state the window in every strategy. Using an unshifted current-bar close to compute VWAP for the same bar would create look-ahead bias; our signal engines use completed bars.
