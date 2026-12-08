"""US stock strategy backtesting engine powered by backtesting.py with safe Plotly/PNG reports."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from tvdot.indicators import compute_indicators
from tvdot.market_data import fetch_ohlcv

BACKTEST_STRATEGIES = [
    "ema_cross",
    "supertrend",
    "rsi_reversion",
    "bb_breakout",
    "macd_trend",
]


def _run_with_backtesting_py(
    df: pd.DataFrame,
    strategy: str,
    cash: float,
    commission: float,
    optimize: bool,
    html_path: Path | None,
) -> tuple[dict[str, Any], pd.Series, pd.Series]:
    from backtesting import Backtest, Strategy  # type: ignore

    ind = compute_indicators(df)

    class EmaCrossStrat(Strategy):
        fast = 20
        slow = 50

        def init(self):
            close = pd.Series(self.data.Close)
            self.ema_fast = self.I(lambda s: pd.Series(s).ewm(span=self.fast, adjust=False).mean(), close)
            self.ema_slow = self.I(lambda s: pd.Series(s).ewm(span=self.slow, adjust=False).mean(), close)

        def next(self):
            if self.ema_fast[-1] > self.ema_slow[-1] and self.ema_fast[-2] <= self.ema_slow[-2]:
                if not self.position:
                    self.buy()
            elif self.ema_fast[-1] < self.ema_slow[-1] and self.ema_fast[-2] >= self.ema_slow[-2]:
                if self.position:
                    self.position.close()

    class SuperTrendStrat(Strategy):
        def init(self):
            self.st_dir = self.I(lambda x: x, ind["SUPERTREND_DIR"].to_numpy())

        def next(self):
            if self.st_dir[-1] == 1 and not self.position:
                self.buy()
            elif self.st_dir[-1] == -1 and self.position:
                self.position.close()

    class RsiReversionStrat(Strategy):
        buy_rsi = 30
        sell_rsi = 65

        def init(self):
            self.rsi = self.I(lambda x: x, ind["RSI"].fillna(50).to_numpy())

        def next(self):
            if self.rsi[-1] < self.buy_rsi and not self.position:
                self.buy()
            elif self.rsi[-1] > self.sell_rsi and self.position:
                self.position.close()

    class BbBreakoutStrat(Strategy):
        def init(self):
            self.bb_up = self.I(lambda x: x, ind["BB_UPPER"].bfill().to_numpy())
            self.bb_mid = self.I(lambda x: x, ind["BB_MID"].bfill().to_numpy())

        def next(self):
            price = self.data.Close[-1]
            if price > self.bb_up[-1] and not self.position:
                self.buy()
            elif price < self.bb_mid[-1] and self.position:
                self.position.close()

    class MacdTrendStrat(Strategy):
        def init(self):
            self.macd = self.I(lambda x: x, ind["MACD"].fillna(0).to_numpy())
            self.sig = self.I(lambda x: x, ind["MACD_SIGNAL"].fillna(0).to_numpy())
            self.sma200 = self.I(lambda x: x, ind["SMA200"].bfill().to_numpy())

        def next(self):
            if self.macd[-1] > self.sig[-1] and self.data.Close[-1] > self.sma200[-1]:
                if not self.position:
                    self.buy()
            elif self.macd[-1] < self.sig[-1] and self.position:
                self.position.close()

    strat_map = {
        "ema_cross": EmaCrossStrat,
        "supertrend": SuperTrendStrat,
        "rsi_reversion": RsiReversionStrat,
        "bb_breakout": BbBreakoutStrat,
        "macd_trend": MacdTrendStrat,
    }
    if strategy not in strat_map:
        raise ValueError(f"Unknown strategy '{strategy}'. Available: {', '.join(BACKTEST_STRATEGIES)}")

    bt = Backtest(df, strat_map[strategy], cash=cash, commission=commission, finalize_trades=True)
    best_params: dict[str, Any] = {}
    if optimize and strategy == "ema_cross":
        best_stats = None
        best_sharpe = -1e9
        for f in (9, 12, 20):
            for s in (30, 50, 100):
                if f >= s:
                    continue
                cand = bt.run(fast=f, slow=s)
                sh = float(cand.get("Sharpe Ratio", -1e9))
                if np.isnan(sh):
                    sh = -1e9
                if best_stats is None or sh > best_sharpe:
                    best_sharpe = sh
                    best_stats = cand
                    best_params = {"fast": f, "slow": s}
        stats = best_stats
    elif optimize and strategy == "rsi_reversion":
        best_stats = None
        best_sharpe = -1e9
        for b in (25, 30, 35):
            for s in (60, 65, 75):
                if b >= s:
                    continue
                cand = bt.run(buy_rsi=b, sell_rsi=s)
                sh = float(cand.get("Sharpe Ratio", -1e9))
                if np.isnan(sh):
                    sh = -1e9
                if best_stats is None or sh > best_sharpe:
                    best_sharpe = sh
                    best_stats = cand
                    best_params = {"buy_rsi": b, "sell_rsi": s}
        stats = best_stats
    else:
        stats = bt.run()

    if html_path is not None:
        try:
            bt.plot(filename=str(html_path), open_browser=False)
        except Exception:
            pass  # Fallback Plotly HTML will be written by caller if needed

    eq_df = stats._equity_curve
    equity = eq_df["Equity"]
    drawdown = -eq_df["DrawdownPct"] * 100.0

    def _f(key: str, default: float = 0.0) -> float:
        val = stats.get(key, default)
        try:
            f = float(val)
            return 0.0 if np.isnan(f) or np.isinf(f) else round(f, 2)
        except Exception:
            return default

    ret = _f("Return [%]")
    bh = _f("Buy & Hold Return [%]")
    metrics = {
        "engine": "backtesting.py",
        "best_params": best_params,
        "return_pct": ret,
        "buy_hold_pct": bh,
        "excess_return_pct": round(ret - bh, 2),
        "ann_return_pct": _f("Return (Ann.) [%]"),
        "max_drawdown_pct": _f("Max. Drawdown [%]"),
        "sharpe_ratio": _f("Sharpe Ratio"),
        "win_rate_pct": _f("Win Rate [%]"),
        "profit_factor": _f("Profit Factor"),
        "trades": int(stats.get("# Trades", 0)),
        "final_equity": _f("Equity Final [$]", cash),
    }
    return metrics, equity, drawdown


def _save_equity_charts(
    symbol: str,
    strategy: str,
    df: pd.DataFrame,
    equity: pd.Series,
    drawdown: pd.Series,
    cash: float,
    png_path: Path,
    html_path: Path,
) -> None:
    bh_equity = cash * (df["Close"] / float(df["Close"].iloc[0]))
    bh_equity = bh_equity.reindex(equity.index).ffill()

    # PNG Equity + Drawdown
    plt.rcParams.update(
        {
            "figure.facecolor": "#131722",
            "axes.facecolor": "#181c27",
            "axes.edgecolor": "#232938",
            "axes.labelcolor": "#d1d4dc",
            "xtick.color": "#787b86",
            "ytick.color": "#d1d4dc",
            "grid.color": "#232938",
            "font.family": "DejaVu Sans",
        }
    )
    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(12, 7), sharex=True, gridspec_kw={"height_ratios": [3, 1.2], "hspace": 0.1})
    ax1.grid(True, linestyle="--", linewidth=0.5, alpha=0.6)
    ax1.plot(equity.index, equity.values, color="#26a69a", linewidth=2.0, label=f"Strategy ({strategy})")
    ax1.plot(bh_equity.index, bh_equity.values, color="#90a4ae", linewidth=1.4, linestyle="--", label="Buy & Hold")
    ax1.set_title(f"{symbol.upper()} Backtest: {strategy}", loc="left", color="#d1d4dc", fontsize=12, fontweight="bold")
    ax1.set_ylabel("Equity (USD)")
    ax1.legend(loc="upper left", frameon=True, facecolor="#1e222d", edgecolor="#232938", labelcolor="#d1d4dc")

    ax2.grid(True, linestyle="--", linewidth=0.5, alpha=0.6)
    ax2.fill_between(drawdown.index, drawdown.values, 0, color="#ef5350", alpha=0.45)
    ax2.plot(drawdown.index, drawdown.values, color="#ef5350", linewidth=1.0)
    ax2.set_ylabel("Drawdown (%)")

    png_path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=150, bbox_inches="tight", facecolor="#131722")
    plt.close(fig)

    if not html_path.exists() or html_path.stat().st_size == 0:
        pfig = make_subplots(rows=2, cols=1, shared_xaxes=True, row_heights=[0.7, 0.3], vertical_spacing=0.05)
        pfig.add_trace(go.Scatter(x=equity.index, y=equity.values, name=f"Strategy ({strategy})", line=dict(color="#26a69a", width=2)), row=1, col=1)
        pfig.add_trace(go.Scatter(x=bh_equity.index, y=bh_equity.values, name="Buy & Hold", line=dict(color="#90a4ae", dash="dash")), row=1, col=1)
        pfig.add_trace(go.Scatter(x=drawdown.index, y=drawdown.values, name="Drawdown %", fill="tozeroy", line=dict(color="#ef5350")), row=2, col=1)
        pfig.update_layout(template="plotly_dark", paper_bgcolor="#131722", plot_bgcolor="#181c27", title=f"{symbol.upper()} Backtest ({strategy})", height=700)
        pfig.write_html(str(html_path), include_plotlyjs="cdn")


def run_backtest(
    symbol: str,
    strategy: str = "ema_cross",
    period: str = "2y",
    interval: str = "1d",
    cash: float = 10000.0,
    commission: float = 0.001,
    optimize: bool = False,
    output_dir: str | Path = "outputs",
    include_series: bool = False,
) -> dict[str, Any]:
    """Run strategy backtest on US stock OHLCV data and save PNG + HTML reports."""
    sym = symbol.strip().upper()
    df = fetch_ohlcv(sym, period=period, interval=interval)
    if df.empty or len(df) < 60:
        raise ValueError(f"Insufficient OHLCV bars for backtesting {sym} ({len(df)} bars)")

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    png_path = out_dir / f"{sym}_{strategy}_backtest.png"
    html_path = out_dir / f"{sym}_{strategy}_backtest.html"

    metrics, equity, drawdown = _run_with_backtesting_py(
        df=df,
        strategy=strategy,
        cash=cash,
        commission=commission,
        optimize=optimize,
        html_path=html_path,
    )
    _save_equity_charts(sym, strategy, df, equity, drawdown, cash, png_path, html_path)

    result: dict[str, Any] = {
        "symbol": sym,
        "strategy": strategy,
        "period": period,
        "interval": interval,
        "bars": len(df),
        "start": str(df.index[0])[:10],
        "end": str(df.index[-1])[:10],
        "initial_cash": cash,
        "commission": commission,
        "metrics": metrics,
        "png_path": str(png_path),
        "html_path": str(html_path),
    }

    if include_series:
        bh_equity = cash * (df["Close"] / float(df["Close"].iloc[0]))
        bh_equity = bh_equity.reindex(equity.index).ffill()
        result["series"] = {
            "dates": [pd.Timestamp(ts).strftime("%Y-%m-%d") for ts in equity.index],
            "equity": [round(float(v), 2) if pd.notna(v) else None for v in equity.values],
            "buy_hold": [round(float(v), 2) if pd.notna(v) else None for v in bh_equity.values],
            "drawdown": [round(float(v), 2) if pd.notna(v) else None for v in drawdown.values],
        }

    return result


def format_backtest_markdown(res: dict[str, Any]) -> str:
    m = res["metrics"]
    lines = [
        f"## Backtest Report: {res['symbol']} · `{res['strategy']}`",
        f"- Range: `{res['start']}` → `{res['end']}` ({res['bars']} bars, interval `{res['interval']}`)",
        f"- Initial Cash: `${res['initial_cash']:,.2f}` | Commission: `{res['commission']*100:.2f}%` | Engine: `{m['engine']}`",
    ]
    if m.get("best_params"):
        lines.append(f"- Optimized Params: `{m['best_params']}`")
    lines.extend(
        [
            "",
            "| Metric | Value |",
            "| :--- | ---: |",
            f"| Total Return | {m['return_pct']:+.2f}% |",
            f"| Buy & Hold Return | {m['buy_hold_pct']:+.2f}% |",
            f"| Excess Return vs B&H | {m['excess_return_pct']:+.2f}% |",
            f"| Annualized Return | {m['ann_return_pct']:+.2f}% |",
            f"| Max Drawdown | {m['max_drawdown_pct']:.2f}% |",
            f"| Sharpe Ratio | {m['sharpe_ratio']:.2f} |",
            f"| Win Rate | {m['win_rate_pct']:.2f}% |",
            f"| Profit Factor | {m['profit_factor']:.2f} |",
            f"| # Trades | {m['trades']} |",
            f"| Final Equity | ${m['final_equity']:,.2f} |",
            "",
            f"- PNG Chart: `{res['png_path']}`",
            f"- Interactive HTML: `{res['html_path']}`",
        ]
    )
    return "\n".join(lines)
