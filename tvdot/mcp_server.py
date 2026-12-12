"""Remote HTTPS / Streamable-HTTP MCP Server for ChatGPT Dot Custom Connector integration.

Run locally or on a cloud host (Railway / Render / Fly.io):
    python -m tvdot.mcp_server --transport streamable-http --host 0.0.0.0 --port 8000
Optional Bearer token protection:
    MCP_AUTH_TOKEN=your-secret-token python -m tvdot.mcp_server --transport streamable-http
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP  # type: ignore

from tvdot.alerts import check_alerts, format_alerts_markdown
from tvdot.analyze import analyze_symbol, format_analysis_markdown
from tvdot.backtest import format_backtest_markdown, run_backtest
from tvdot.chart import render_lightweight_html, render_png_chart
from tvdot.indicators import compute_signal_summary
from tvdot.market_data import fetch_ohlcv
from tvdot.moomoo_sync import fetch_moomoo_watchlist, get_moomoo_settings
from tvdot.news import fetch_news, format_news_markdown
from tvdot.screener import format_screen_markdown, screen_us_stocks
from tvdot.sentiment import build_sentiment_index
from tvdot.social import fetch_social, format_social_markdown
from tvdot.watchlist import (
    format_watchlist_markdown,
    get_watchlist_snapshot,
    save_synced_watchlist,
)
from tvdot.watchlist_monitor import DEFAULT_STRATEGY, format_watchlist_monitor, monitor_watchlist

mcp = FastMCP("us-stock-dot-kit", stateless_http=True)


@mcp.tool()
def us_stock_analyze(symbol: str, timeframes: str = "1wk,1d,1h", include_chart: bool = False) -> str:
    """Run multi-timeframe US stock analysis (trend alignment, S/R levels, ATR risk plan, fundamentals)."""
    tfs = [x.strip() for x in timeframes.split(",") if x.strip()]
    report = analyze_symbol(symbol=symbol, timeframes=tfs, render_chart=include_chart, output_dir="outputs")
    return format_analysis_markdown(report)


@mcp.tool()
def us_stock_indicators(symbol: str, period: str = "6mo", interval: str = "1d") -> str:
    """Compute 20+ technical indicators (EMA/SMA/VWAP/BB/Keltner/SuperTrend/RSI/MACD/KDJ/ADX) and -100..+100 score."""
    df = fetch_ohlcv(symbol, period=period, interval=interval)
    if df.empty:
        return json.dumps({"error": f"No data for {symbol}"})
    return json.dumps(compute_signal_summary(df, symbol), indent=2)


@mcp.tool()
def us_stock_screen(
    universe: str = "us_top50",
    strategy: str = "bullish_trend",
    symbols: str = "",
    expr: str = "",
    top: int = 15,
) -> str:
    """Screen US stocks across mag7/semis/etfs/us_top50 using preset strategies or a safe filter expression."""
    payload = screen_us_stocks(
        universe=universe,
        symbols=symbols or None,
        strategy=strategy,
        expr=expr or None,
        top=top,
    )
    return format_screen_markdown(payload)


@mcp.tool()
def us_stock_backtest(
    symbol: str,
    strategy: str = "ema_cross",
    period: str = "2y",
    interval: str = "1d",
    cash: float = 10000.0,
    optimize: bool = False,
) -> str:
    """Backtest a US stock strategy (ema_cross, supertrend, rsi_reversion, bb_breakout, macd_trend)."""
    res = run_backtest(
        symbol=symbol,
        strategy=strategy,
        period=period,
        interval=interval,
        cash=cash,
        optimize=optimize,
        output_dir="outputs",
    )
    return format_backtest_markdown(res)


@mcp.tool()
def us_stock_check_alerts(config_path: str = "alerts.json", force: bool = False) -> str:
    """Check configured US stock price and indicator alert rules with cooldown deduplication."""
    report = check_alerts(config_path=config_path, state_path="alert_state.json", force=force)
    return format_alerts_markdown(report)


@mcp.tool()
def us_stock_watchlist_monitor(
    group: str = "ALL",
    strategy: str = DEFAULT_STRATEGY,
    expr: str = "",
    interval: str = "15m",
    top: int = 10,
    cooldown_minutes: float = 60,
    preview: bool = False,
) -> str:
    """Screen a watchlist for new intraday hits. Skip delivery on NO_WATCHLIST_ALERTS."""
    report = monitor_watchlist(
        group=group, strategy=strategy, expr=expr, interval=interval,
        top=top, cooldown_minutes=cooldown_minutes, preview=preview,
    )
    return format_watchlist_monitor(report)


@mcp.tool()
def us_stock_generate_chart(
    symbol: str,
    period: str = "6mo",
    interval: str = "1d",
    overlays: str = "EMA20,EMA50,SMA200,BB,SUPERTREND",
    subplots: str = "RSI,MACD",
) -> str:
    """Generate TradingView dark-theme PNG and interactive Lightweight Charts HTML files on the server."""
    df = fetch_ohlcv(symbol, period=period, interval=interval)
    if df.empty:
        return json.dumps({"error": f"No data for {symbol}"})
    out_dir = Path("outputs")
    png_path = render_png_chart(df, symbol, out_dir / f"{symbol.upper()}_{interval}.png", interval=interval, overlays=overlays, subplots=subplots)
    html_path = render_lightweight_html(df, symbol, out_dir / f"{symbol.upper()}_{interval}.html", interval=interval)
    return json.dumps({"symbol": symbol.upper(), "png_path": str(png_path), "html_path": str(html_path)})


@mcp.tool()
def us_stock_watchlist(action: str = "list", group: str = "") -> str:
    """Read the local Moomoo watchlist cache (action='list') or pull from OpenD (action='sync')."""
    act = (action or "list").strip().lower()
    if act == "sync":
        settings = get_moomoo_settings()
        try:
            fetched = fetch_moomoo_watchlist(
                groups=settings["groups"],
                us_only=settings["us_only"],
                equities_only=settings["equities_only"],
            )
        except Exception as exc:
            return (
                f"> **Moomoo 同步失败**：{exc}\n\n"
                "请先启动 Moomoo OpenD 网关并确认 Host / Port，"
                "或安装 `moomoo-api` 后重试；也可继续使用本地手动导入的自选股缓存。"
            )
        save_synced_watchlist(
            fetched["groups"],
            sync_meta={
                "source": fetched.get("source", ""),
                "host": fetched.get("host", ""),
                "port": fetched.get("port", 0),
                "synced_at_utc": fetched.get("synced_at_utc", ""),
                "skipped": fetched.get("skipped", {}),
                "warnings": fetched.get("warnings", []),
            },
        )
        snapshot = get_watchlist_snapshot()
        return "## Moomoo 自选股同步完成\n\n" + format_watchlist_markdown(snapshot, "ALL")
    if act != "list":
        return "未知 action，仅支持 `list` 或 `sync`。"
    snapshot = get_watchlist_snapshot(group=group.strip() or None)
    return format_watchlist_markdown(snapshot, group.strip() or None)


@mcp.tool()
def us_stock_news(symbol: str, days: int = 7, limit: int = 20) -> str:
    """Aggregate recent Yahoo/Alpaca/Finnhub/Google News/SEC filings for a US stock (no LLM calls)."""
    result = fetch_news(symbol, days, limit)
    markdown = format_news_markdown(result)
    return markdown + "\n\n```json\n" + json.dumps(result, ensure_ascii=False, indent=2) + "\n```"


@mcp.tool()
def us_stock_social(symbol: str) -> str:
    """Aggregate Reddit posts and social metrics for a US stock (requires Reddit OAuth credentials)."""
    result = fetch_social(symbol)
    markdown = format_social_markdown(result)
    return markdown + "\n\n```json\n" + json.dumps(result, ensure_ascii=False, indent=2) + "\n```"


@mcp.tool()
def us_stock_sentiment(symbol: str) -> str:
    """Return the independent news + Reddit sentiment index (reference only, never part of the technical score)."""
    news_result = fetch_news(symbol, 7, 50)
    social_result = fetch_social(symbol)
    index = build_sentiment_index(
        news_result.get("items") or [],
        social_result.get("posts") or [],
        social_result.get("metrics"),
    )
    value = index.get("value")
    display = f"{value} / 100（{index.get('label')}）" if value is not None else "样本不足"
    lines = [
        f"## {symbol.upper()} 情绪指数（参考）",
        "",
        f"- 综合：{display}",
        f"- 新闻子指数：{index['news']['value'] if index['news']['value'] is not None else '样本不足'}（样本 {index['news']['count']}）",
        f"- 社交子指数：{index['social']['value'] if index['social']['value'] is not None else '样本不足'}（样本 {index['social']['count']}）",
        f"> {index.get('disclaimer')}",
        "",
        "```json",
        json.dumps({"symbol": symbol.upper(), "sentiment_index": index}, ensure_ascii=False, indent=2),
        "```",
    ]
    return "\n".join(lines)


def _wrap_bearer_auth(app, token: str):
    from starlette.responses import JSONResponse  # type: ignore

    async def middleware(scope, receive, send):
        if scope["type"] == "http":
            headers = dict(scope.get("headers", []))
            auth = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
            if auth != f"Bearer {token}":
                resp = JSONResponse({"error": "Unauthorized"}, status_code=401)
                await resp(scope, receive, send)
                return
        await app(scope, receive, send)

    return middleware


def main() -> None:
    parser = argparse.ArgumentParser(description="Run US Stock Dot Kit MCP Server")
    parser.add_argument("--transport", choices=["streamable-http", "sse", "stdio"], default="streamable-http")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8000")))
    args = parser.parse_args()

    if args.transport == "stdio":
        mcp.run(transport="stdio")
        return

    import uvicorn  # type: ignore

    asgi_app = mcp.streamable_http_app() if args.transport == "streamable-http" else mcp.sse_app()
    auth_token = os.getenv("MCP_AUTH_TOKEN", "").strip()
    if auth_token:
        asgi_app = _wrap_bearer_auth(asgi_app, auth_token)

    uvicorn.run(asgi_app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
