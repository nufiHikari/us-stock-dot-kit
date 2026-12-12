# US Stock TradingView-Replacement Skill (`us-stock-dot-kit`)

Use this skill whenever the user asks for US stock charting, technical indicators, stock screening, scheduled price/indicator alerts, strategy backtesting, or AI co-pilot market briefings.

## Setup (Run Once in Cloud Environment)

```bash
pip install -e .
# or with uv:
# uv sync
tvdot alert init
```

Verify installation:
```bash
tvdot indicators NVDA --tail 3
```

## Core Workflows

### 1. Charting (`tvdot chart`)
Generate both a TradingView dark-theme PNG (for immediate visual inspection / sharing in chat) and an interactive TradingView Lightweight Charts HTML file:
```bash
tvdot chart <SYMBOL> --period 6mo --interval 1d --overlays EMA20,EMA50,SMA200,BB,SUPERTREND --subplots RSI,MACD --format both --out outputs/
```
- Intraday intervals: `5m`, `15m`, `30m`, `1h` (period auto-clamped to Yahoo Finance limits).
- Use `--html-engine plotly` for multi-panel Plotly HTML instead of Lightweight Charts.

### 2. Technical Indicators (`tvdot indicators`)
Compute 20+ indicators (`SMA5/10/20/50/200`, `EMA9/20/50`, `VWAP`, `Bollinger Bands`, `Keltner Channel`, `BB Squeeze`, `Donchian`, `SuperTrend`, `Ichimoku`, `RSI`, `MACD`, `KDJ`, `Williams %R`, `MFI`, `ADX/+DI/-DI`, `ATR`, `OBV`, `Volume Ratio`) and a `-100..+100` composite score:
```bash
tvdot indicators <SYMBOL> --period 6mo --interval 1d --tail 10
```

### 3. US Stock Screener (`tvdot screen`)
Scan preset universes (`us_top50`, `mag7`, `semis`, `etfs`) or custom `--symbols`:
```bash
tvdot screen --universe us_top50 --strategy bullish_trend --top 15
tvdot screen --universe semis --strategy bb_squeeze
tvdot screen --universe us_top50 --expr "RSI < 35 and VOL_RATIO > 1.5 and CLOSE > SMA200"
```
Available strategies: `all`, `bullish_trend`, `oversold_bounce`, `bb_squeeze`, `volume_breakout`, `macd_golden_cross`, `supertrend_flip`, `high_momentum`.

Scan the locally synced or imported self-selected stocks with `tvdot screen --universe watchlist` or `tvdot screen --universe "watchlist:<group>"`.

For intraday watchlist push, schedule `tvdot watchlist monitor` during the US regular session and preserve the watchlist cache and monitor state between runs. It defaults to 15-minute bars, `volume_breakout`, all groups and a 60-minute cooldown. Use `--group` for a named group, `--strategy all --expr "RSI < 35 and VOL_RATIO > 1.5"` for an expression-only filter, and `--preview` for a dry run during setup. The scan guards US holidays and early closes and evaluates only completed bars. When output begins with `NO_WATCHLIST_ALERTS`, send no notification. For actual hits, deliver the report with bar time and data source. Treat `WATCHLIST_SCAN_FAILED` or any command error as a task error.

### 4. Scheduled Alerts (`tvdot alert`)
Manage and evaluate alert rules (`alerts.json`) with cooldown deduplication (`alert_state.json`):
```bash
tvdot alert add NVDA --condition rsi_below --threshold 35 --note "NVDA oversold pullback"
tvdot alert add SPY --condition supertrend_bear --note "SPY trend reversal warning"
tvdot alert check --config alerts.json --chart --out outputs/
```
**Scheduled Task Protocol (US Eastern Time / America/New_York):**
- Pre-market brief: `09:00 ET` Mon-Fri (`tvdot screen` + watchlist check).
- Intraday scan: every `30m` between `09:30–16:00 ET` Mon-Fri (`tvdot alert check --config alerts.json --chart`).
- **Silent Rule**: If `tvdot alert check` outputs `NO_ALERTS_TRIGGERED`, do NOT send an alert notification to the user. Only notify when 1 or more rules trigger, attaching the triggered summary and PNG chart.
- Post-close recap: `16:15 ET` Mon-Fri (`tvdot analyze SPY` + `QQQ` + user's watchlist).

### 5. Strategy Backtesting (`tvdot backtest`)
Run `backtesting.py` simulations with equity curve PNG + interactive HTML report:
```bash
tvdot backtest <SYMBOL> --strategy supertrend --period 2y --cash 10000 --commission 0.001 --out outputs/
tvdot backtest <SYMBOL> --strategy ema_cross --period 2y --optimize --out outputs/
```
Strategies: `ema_cross`, `supertrend`, `rsi_reversion`, `bb_breakout`, `macd_trend`.

### 6. AI Co-Pilot Briefing (`tvdot analyze`)
Generate multi-timeframe (`1wk`, `1d`, `1h`) trend alignment, support/resistance pivots, ATR-based stop/target risk plan, fundamentals, and a chart:
```bash
tvdot analyze <SYMBOL> --timeframes 1wk,1d,1h --chart --out outputs/
```
Synthesize the structured output into:
1. Multi-timeframe trend consensus (Weekly vs Daily vs Hourly).
2. Key support/resistance & invalidation levels.
3. Objective bull/bear scenarios & ATR risk-reward framing (never promise returns; include research-only disclaimer).
