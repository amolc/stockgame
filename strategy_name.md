# Intraday Technical Strategy Research Specification

**File:** `strategy_name.md`  
**Version:** 1.0  
**Objective:** Research and validate pure technical-indicator intraday strategies targeting an out-of-sample annualised portfolio Sharpe ratio above 2.0 after realistic trading costs.

## 1. Scope and constraints

### 1.1 Research universes

Treat the two markets as separate research universes with separate configurations and performance reports:

- **Crypto:** liquid spot pairs initially; perpetual futures may be evaluated separately.
- **Equities:** liquid listed equities in the selected market (US or India). Apply market-specific session, corporate-action, short-sale and trading-cost rules.

Do not combine crypto and equity observations in a single instrument-level backtest. Portfolio combination may be evaluated only after each market has passed its own validation.

### 1.2 Trading style

- Intraday only; no intentional overnight equity positions.
- Primary signal timeframe: 5-minute bars.
- Confirmation/context timeframe: 15-minute bars.
- Secondary research timeframes: 1-minute and 3-minute.
- Use completed bars only.
- Signals are generated at bar close and, unless explicitly modelled otherwise, executed no earlier than the next bar.
- Long and short signals may be tested where the instrument and venue permit them.
- No fundamental, news, order-book, sentiment or machine-learning features. Signal inputs must be price/volume-derived technical indicators.

### 1.3 Research targets

These are research objectives, not expected or guaranteed outcomes:

| Metric | Target / criterion |
|---|---:|
| Final portfolio annualised out-of-sample Sharpe | > 2.0 |
| Initial strategy screening Sharpe | > 1.5 out of sample |
| Maximum portfolio drawdown | < 15% target |
| Profit factor | > 1.5 screening target |
| Risk per trade | 0.25%–0.50% of equity, subject to portfolio risk limits |
| Strategy diversity | Prefer 3–5 low-correlation strategies |
| Trade sample | Prefer at least 200–300 trades per strategy; assess statistical power rather than treating this as a guarantee |

Calculate Sharpe from daily marked-to-market portfolio returns, including unrealised P&L and costs. Use the correct annualisation convention for the market calendar. Do not annualise minute-bar Sharpe using a naive square-root-of-bars rule.

## 2. Common indicator definitions

Use consistent, documented implementations across all strategies:

- EMA: exponential moving average.
- RSI: Wilder RSI.
- ADX: Wilder directional movement index.
- ATR: Wilder average true range.
- Bollinger Bands: 20-period SMA with 2 standard deviations by default.
- Bollinger Band Width: `(upper_band - lower_band) / middle_band`.
- MACD: EMA(12) minus EMA(26), signal EMA(9), unless parameters are being tested.
- ROC: percentage rate of change over a defined lookback.
- Donchian high/low: highest high / lowest low over the prior N completed bars, excluding the current signal bar.
- VWAP: cumulative price-volume VWAP within the configured session; compare session VWAP with rolling VWAP as separate experiments.
- Stochastic RSI: Stochastic transform of RSI, with parameters explicitly recorded.
- Keltner Channels: EMA centreline with ATR-based bands; record the exact multiplier.

All indicators must be calculated using information available at the decision timestamp. Prevent look-ahead from current-bar highs/lows, future bars, session totals or improperly shifted rolling windows.

## 3. Strategy A — Multi-timeframe trend continuation

**Hypothesis:** When short-term and medium-term trend direction align and trend strength is sufficient, price momentum may continue over the next several bars.

### Indicators

- EMA(9), EMA(21), EMA(50) on the 5-minute timeframe.
- ADX(14) on the 5-minute timeframe.
- RSI(14) on the 5-minute timeframe.
- EMA(21) and EMA(50) on the 15-minute timeframe.
- ATR(14) for risk and stop sizing.

### Long entry

At a completed 5-minute bar close, enter long at the next executable price only if all conditions hold:

1. `EMA9_5m > EMA21_5m > EMA50_5m`.
2. `ADX14_5m > 20`.
3. `RSI14_5m` is between 52 and 70 inclusive.
4. The completed 15-minute context has `EMA21_15m > EMA50_15m`.
5. Price is above the 5-minute EMA21.

### Short entry

Reverse the directional conditions:

1. `EMA9_5m < EMA21_5m < EMA50_5m`.
2. `ADX14_5m > 20`.
3. `RSI14_5m` is between 30 and 48 inclusive.
4. `EMA21_15m < EMA50_15m`.
5. Price is below the 5-minute EMA21.

### Exit and risk

- Initial stop: 1.5 × ATR(14) from entry, with the ATR value fixed at signal/entry time.
- Optional trailing stop: 2.0 × ATR from the most favourable price since entry.
- Exit on EMA9/EMA21 opposite crossover, stop execution, or configured maximum holding period.
- Test a VWAP or EMA21 exit as a separate variant, not simultaneously as an unrecorded rule.

### Parameters to test

EMA fast/medium/slow combinations around (8–10), (18–24), and (40–60); ADX threshold 18–25; RSI bands; stop multiple 1.0–2.5 ATR; maximum holding period 3–24 bars. Use a predeclared, bounded search space.

## 4. Strategy B — Bollinger Band mean reversion

**Hypothesis:** In non-trending conditions, an extreme deviation from a moving average followed by a close back inside the band may revert toward the band midpoint or VWAP.

### Indicators

- Bollinger Bands(20, 2).
- RSI(7) and RSI(14).
- ADX(14).
- VWAP.
- ATR(14).

### Long entry

1. The prior completed bar closed below its lower Bollinger Band.
2. The current completed bar closes back above the lower Bollinger Band.
3. RSI(7) is below 30 at the signal close.
4. ADX(14) is below 20.
5. Optional filter variant: price is not below a falling 15-minute EMA50. Test this as a separate variant.

Enter at the next executable price.

### Short entry

1. The prior completed bar closed above its upper Bollinger Band.
2. The current completed bar closes back below the upper Bollinger Band.
3. RSI(7) is above 70.
4. ADX(14) is below 20.

### Exit and risk

- Primary target: Bollinger middle band.
- Alternative target: session VWAP.
- Initial stop: 1.25–1.75 × ATR(14) beyond entry.
- Time stop: exit after 6–12 bars if neither stop nor target has been reached.
- Do not open a second position in the same direction while a position is active.

### Parameters to test

Band length 15–30; standard deviation 1.5–2.5; RSI thresholds 20–35 / 65–80; ADX ceiling 15–25; stop and time-stop ranges. Test immediate band-touch entries separately from close-back-inside confirmation.

## 5. Strategy C — Volatility squeeze breakout

**Hypothesis:** A contraction in realised price range followed by a confirmed directional break may precede an expansion move.

### Indicators

- Bollinger Bands(20, 2).
- Keltner Channels(20, 1.5 ATR) as an initial configuration.
- Donchian Channels(20).
- ADX(14).
- ATR(14).

### Squeeze definition

A squeeze exists when the Bollinger Bands are fully inside the Keltner Channels:

- `BB_upper < KC_upper`, and
- `BB_lower > KC_lower`.

Require at least 3 consecutive completed bars in squeeze for the initial version.

### Long entry

1. A squeeze occurred within the preceding 1–10 bars.
2. A completed bar closes above the prior 20-bar Donchian high.
3. ADX(14) is rising versus the prior completed bar.
4. The breakout bar closes above its open.

### Short entry

Reverse the breakout direction and require a close below the prior 20-bar Donchian low.

### Exit and risk

- Initial stop: 1.5 × ATR(14).
- Trailing stop: 2.0 × ATR from the best favourable price.
- Exit on opposite Donchian break, stop, or maximum holding period of 12–24 bars.
- Avoid repeated entries from the same squeeze event until the strategy has exited and a new squeeze has formed.

### Parameters to test

Squeeze duration 2–8 bars; Donchian length 10–40; Keltner ATR multiplier 1.25–2.0; ADX rising / threshold filters; ATR stops 1.0–2.5.

## 6. Strategy D — VWAP deviation reversion

**Hypothesis:** During non-trending intraday conditions, unusually large deviations from session VWAP may revert toward VWAP.

### Indicators

- Session VWAP.
- Standard-deviation bands around VWAP.
- RSI(14).
- ADX(14).
- EMA(20).
- ATR(14).

### Long entry

1. Price trades or closes below VWAP minus 2 standard deviations.
2. RSI(14) is below 30.
3. ADX(14) is below 20.
4. A completed bar closes back above the lower deviation band.

### Short entry

1. Price trades or closes above VWAP plus 2 standard deviations.
2. RSI(14) is above 70.
3. ADX(14) is below 20.
4. A completed bar closes back below the upper deviation band.

### Exit and risk

- Primary target: session VWAP.
- Initial stop: 1.25 × ATR(14) beyond entry.
- Time stop: 6–12 bars.
- Equity VWAP must reset at the actual exchange session open.
- Crypto experiments must separately identify the VWAP anchor: UTC day, exchange-defined session, or rolling window. Do not mix these variants.

## 7. Strategy E — Momentum acceleration

**Hypothesis:** Increasing momentum and trend strength, combined with price confirmation, may identify continuation before a slower moving-average crossover.

### Indicators

- MACD(12,26,9).
- ROC(5) and ROC(10).
- RSI(14).
- ADX(14).
- ATR(14).

### Long entry

1. MACD histogram is positive.
2. MACD histogram has increased for at least 2 consecutive completed bars.
3. ROC(5) is positive and above its predeclared threshold.
4. RSI(14) is between 55 and 75.
5. ADX(14) is rising and above 18.
6. Price closes above EMA(20).

### Short entry

Reverse the directional conditions: negative MACD histogram, decreasing histogram for at least 2 bars, negative ROC, RSI between 25 and 45, rising ADX above 18, and close below EMA20.

### Exit and risk

- Initial stop: 1.5 × ATR(14).
- Exit when the MACD histogram changes sign, the stop is hit, or the maximum holding period is reached.
- Test a 2 × ATR trailing stop as a separate variant.

## 8. Strategy F — Donchian breakout with ATR expansion

**Hypothesis:** A break of a recent price extreme accompanied by increasing ATR may indicate a sustained directional move.

### Indicators

- Donchian Channels(20), with alternative lengths 10, 30 and 40.
- ATR(14).
- EMA(50).
- ADX(14).

### Long entry

1. Completed close is above the prior N-bar Donchian high.
2. ATR(14) is greater than its 20-bar moving average.
3. Price is above EMA(50).
4. ADX(14) is above 18.

### Short entry

1. Completed close is below the prior N-bar Donchian low.
2. ATR(14) is greater than its 20-bar moving average.
3. Price is below EMA(50).
4. ADX(14) is above 18.

### Exit and risk

- Initial stop: 1.5 × ATR(14).
- Trailing stop: 2.0 × ATR.
- Exit on opposite Donchian breakout, stop, or maximum holding period of 24 bars.
- Prevent duplicate entries on consecutive bars from the same breakout.

## 9. Strategy G — Stochastic RSI exhaustion reversal

**Hypothesis:** Following an extended short-term move, a momentum oscillator reversal may identify a countertrend move, particularly when trend strength is weak.

### Indicators

- Stochastic RSI(14,14,3,3).
- RSI(14).
- Bollinger Bands(20,2).
- EMA(50).
- ADX(14).
- ATR(14).

### Long entry

1. Stochastic RSI %K crosses above %D.
2. The cross occurs while %K was below 0.20 on the prior completed bar.
3. RSI(14) is below 40.
4. ADX(14) is below 20.
5. Price closes back inside the lower Bollinger Band.

### Short entry

Reverse the conditions: %K crosses below %D after being above 0.80, RSI above 60, ADX below 20, and price closes back inside the upper band.

### Exit and risk

- Target: Bollinger middle band.
- Initial stop: 1.25–1.5 × ATR(14).
- Time stop: 6–10 bars.
- Do not trade against a strong 15-minute trend in the initial version.

## 10. Shared position sizing and trade management

Apply identical risk accounting across strategies so that performance comparisons are meaningful.

### Position sizing

For each new trade:

`risk_budget = current_equity × risk_fraction`

`unit_risk = abs(entry_price - initial_stop_price) × point_value`

`quantity = floor(risk_budget / unit_risk)`

Then cap quantity by instrument liquidity, leverage, venue limits and portfolio exposure. Include expected entry/exit costs in effective risk where possible.

Initial risk fraction: 0.25% of current equity per trade. Test 0.50% only after strategy validation.

### Portfolio constraints

- Enforce a portfolio-level open-risk limit.
- Limit aggregate exposure to highly correlated assets.
- Do not assume separate strategy names imply independent risk.
- Avoid pyramiding in the initial research version.
- Define whether opposite signals close, reverse or are ignored; use one consistent policy per experiment.
- Apply daily loss limits and market-specific position limits as separate risk controls.

## 11. Research and validation protocol

### 11.1 Data splits

Use chronological, non-random splits. Initial proposal:

- Training: 36 months.
- Validation: 6 months.
- Out-of-sample test: 6 months.
- Roll forward by 6 months and repeat.
- Preserve a final untouched holdout period for the final chosen configuration.

If available history is shorter, use proportionally shorter windows but clearly disclose the reduced evidence. Avoid using the final holdout to tune rules.

### 11.2 Parameter selection

- Define parameter ranges before running optimisation.
- Prefer broad stable parameter regions over a single sharp optimum.
- Use coarse grid or random search with a recorded experiment budget.
- Record every tested configuration, including failed experiments.
- Select using validation performance and robustness, not training Sharpe alone.
- Do not repeatedly tune against the same out-of-sample period.

### 11.3 Robustness tests

Every candidate strategy must undergo:

1. Parameter-neighbourhood stability test.
2. Multiple chronological walk-forward folds.
3. Asset-by-asset performance analysis.
4. Trending, ranging and high-volatility regime analysis.
5. Increased-cost scenarios: base, +50%, and +100%.
6. Slippage sensitivity and delayed-entry tests.
7. Trade-sequence Monte Carlo / bootstrap analysis.
8. Confidence intervals for Sharpe and expectancy.
9. Multiple-testing adjustment, including Deflated Sharpe Ratio where feasible.
10. Probability of Backtest Overfitting assessment where the experiment design supports it.

### 11.4 Acceptance criteria

A strategy may advance to paper trading only if:

- Net out-of-sample Sharpe is positive and preferably above 1.5.
- Results are not dominated by one asset, one month or a handful of trades.
- Performance remains positive under plausible cost and slippage stress.
- Parameter-neighbourhood results are reasonably stable.
- Drawdown and tail-loss behaviour are acceptable.
- Trade count and confidence intervals provide adequate evidence.

The portfolio—not necessarily every component strategy—must demonstrate the final Sharpe target above 2.0 out of sample. Do not force the result by selecting only the best historical variants.

## 12. Execution assumptions required in simulation

Although execution is provided by the existing trading engine, the strategy backtest must specify these assumptions:

- Signal timestamp and earliest permitted execution timestamp.
- Market, limit or stop order type.
- Bid/ask spread and commission schedule.
- Slippage model, including volatility and liquidity sensitivity.
- Partial fills and rejected orders where relevant.
- Stop gaps and intrabar stop/target ordering.
- Crypto funding and exchange fees for perpetuals.
- Equity session boundaries, halts, auctions, borrow availability and short-sale restrictions.
- Corporate-action-adjusted equity history.
- No use of a bar's final close as both signal input and guaranteed fill price.

If both stop and target are touched within the same OHLC bar and their order cannot be known, use conservative sequencing or finer-grained data. Document the chosen rule.

## 13. Experiment naming and reporting

Use stable identifiers for every experiment:

`{market}_{asset}_{timeframe}_{strategy}_{parameter_version}_{fold}`

Example:

`CRYPTO_BTCUSDT_5M_TREND_A_V01_WF03`

For every run, preserve:

- Strategy ID and source-code version.
- Instrument universe and data range.
- Indicator definitions and parameters.
- Entry, exit and risk rules.
- Cost and slippage assumptions.
- Training, validation and test windows.
- Number of trades.
- Gross and net returns.
- Daily Sharpe, Sortino, Calmar and maximum drawdown.
- Profit factor, win rate and expectancy.
- Asset and regime breakdown.
- Parameter sensitivity and robustness outcomes.

## 14. Research sequence

1. Implement and test Strategies A, B and C first.
2. Run baseline backtests on 5-minute data with 15-minute confirmation where specified.
3. Compare net results across assets and chronological folds.
4. Add Strategies D, E and F.
5. Add Strategy G only after the core reversal and trend families have been assessed.
6. Reject unstable or cost-sensitive variants.
7. Analyse pairwise correlation of daily strategy returns.
8. Construct a portfolio from genuinely complementary strategies.
9. Validate the combined portfolio on untouched data.
10. Paper trade before considering live deployment.

## 15. Non-negotiable research rules

- No look-ahead bias.
- No survivorship bias in equity universes.
- No unrecorded parameter changes.
- No tuning on the final holdout.
- No ignoring transaction costs, funding or borrow costs.
- No assuming all OHLC intrabar events have a known sequence.
- No claiming Sharpe 2+ from in-sample results.
- No portfolio diversification claims based solely on different strategy labels.
- Report negative and inconclusive findings, not just successful configurations.

**Final objective:** Identify a small number of technically distinct, statistically defensible intraday strategies whose combined, net-of-cost, out-of-sample daily-return series demonstrates a robust annualised Sharpe ratio above 2.0 without unacceptable drawdown or concentration risk.
