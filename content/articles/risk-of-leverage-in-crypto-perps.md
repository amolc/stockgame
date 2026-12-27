---
title: "Leverage, funding and liquidation: the risks behind perpetual futures"
description: "A practical checklist for sizing crypto perpetual positions without blowing up an account."
excerpt: "Leverage magnifies P/L and mistakes. Understand margin, funding and liquidation before enabling live bots."
date: 2026-12-05
category: Risk
read_time: 6 min read
author: QuantBots Research
---

## Leverage is a sizing decision

On USDⓈ-M futures, the exchange lets you choose leverage up to high multiples. That does not mean you should use it. The relevant number is the notional exposure of each trade relative to equity. A 20x account label does not change the stop distance; it changes how much margin is locked and how close liquidation sits.

At QuantBots.co we keep risk per trade small — typically a fraction of one percent of equity — and let the strategy's stop define the position size.

## Funding is not a footnote

Perpetual futures pay funding every few hours. A position held across several funding windows can lose more to funding than to fees. Short timeframes and defined holding periods reduce that exposure, but funding still matters during extreme crowding.

## Liquidation happens before your stop

Exchange liquidation engines can close positions before a wide stop is reached, especially with cross margin and multiple open positions. Isolated margin or portfolio margin settings change the math. Paper and demo modes are useful for checking behaviour, but they do not eliminate execution risk on a live account.

## A practical checklist

- Start in paper mode; move to a small live size only after observing fills.
- Keep leverage low relative to the strategy's maximum historical drawdown.
- Review open positions and stops after volatility events.
- Never risk capital you cannot afford to lose.
- Remember that past performance and backtests are not guarantees.

The risk disclaimer on every strategy page is not decoration. Read it before enabling a live bot.
