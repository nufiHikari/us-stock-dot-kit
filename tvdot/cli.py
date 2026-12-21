"""Command-line interface for us-stock-dot-kit (`tvdot`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from tvdot.alerts import (
    SUPPORTED_CONDITIONS,
    add_alert_rule,
    check_alerts,
    format_alerts_markdown,
    init_alerts_config,
    load_alerts_config,
    remove_alert_rule,
)
from tvdot.analyze import analyze_symbol, format_analysis_markdown
from tvdot.backtest import BACKTEST_STRATEGIES, format_backtest_markdown, run_backtest
from tvdot import shuji as shuji_feed
from tvdot import watchlist as watchlist_store
from tvdot.chart import render_lightweight_html, render_plotly_html, render_png_chart
from tvdot.indicators import compute_indicators, compute_signal_summary, sanitize_records
from tvdot.market_data import UNIVERSES, fetch_ohlcv
from tvdot.moomoo_sync import fetch_moomoo_watchlist, get_moomoo_settings, test_moomoo_connection
from tvdot.news import fetch_news, format_news_markdown, get_news_settings
from tvdot.screener import STRATEGIES, format_screen_markdown, screen_us_stocks
from tvdot.sentiment import build_sentiment_index
from tvdot.social import fetch_social, format_social_markdown
from tvdot.watchlist_monitor import (
    DEFAULT_STATE_PATH,
    DEFAULT_STRATEGY,
    INTERVALS,
    format_watchlist_monitor,
    monitor_watchlist,
)


def _cmd_chart(args: argparse.Namespace) -> int:
    sym = args.symbol.strip().upper()
    df = fetch_ohlcv(
        sym,
        period=args.period,
        interval=args.interval,
        prepost=args.prepost,
        source=args.source,
    )
    if df.empty:
        print(f"Error: No data found for {sym}", file=sys.stderr)
        return 1

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    generated: list[str] = []

    if args.format in {"both", "png"}:
        png_path = out_dir / f"{sym}_{args.interval}.png"
        render_png_chart(
            df,
            sym,
            png_path,
            interval=args.interval,
            overlays=args.overlays,
            subplots=args.subplots,
        )
        generated.append(str(png_path))

    if args.format in {"both", "html"}:
        html_path = out_dir / f"{sym}_{args.interval}.html"
        if args.html_engine == "plotly":
            render_plotly_html(df, sym, html_path, interval=args.interval)
        else:
            render_lightweight_html(df, sym, html_path, interval=args.interval)
        generated.append(str(html_path))

    for p in generated:
        print(f"Generated: {p}")
    return 0


def _cmd_indicators(args: argparse.Namespace) -> int:
    sym = args.symbol.strip().upper()
    df = fetch_ohlcv(
        sym,
        period=args.period,
        interval=args.interval,
        prepost=args.prepost,
        source=args.source,
    )
    if df.empty:
        print(f"Error: No data found for {sym}", file=sys.stderr)
        return 1

    ind = compute_indicators(df)
    summary = compute_signal_summary(df, sym)
    tail_df = ind.tail(args.tail).copy()
    tail_df.insert(0, "Timestamp", tail_df.index.strftime("%Y-%m-%d %H:%M"))

    cols = [
        "Timestamp", "Close", "Volume", "EMA20", "EMA50", "SMA200", "VWAP",
        "RSI", "MACD", "MACD_SIGNAL", "KDJ_J", "ADX", "ATR", "SUPERTREND", "BB_SQUEEZE", "VOL_RATIO",
    ]
    avail = [c for c in cols if c in tail_df.columns]
    records = sanitize_records(tail_df[avail].to_dict(orient="records"))

    if args.json:
        print(json.dumps({"summary": summary, "recent": records}, indent=2))
        return 0

    print(f"## {sym} ({args.interval}) | Score: {summary['score']:+d} [{summary['trend']}]")
    print(f"- Close: {summary['close']} ({summary['change_pct']:+.2f}%) | RSI14: {summary['rsi14']} | MACD: {summary['macd_status']} | SuperTrend: {summary['supertrend_dir']} ({summary['supertrend']})")
    print(f"- Supports: 20D={summary['support_20d']}, EMA20={summary['ema20']}, SMA200={summary['sma200']} | 20D High={summary['resistance_20d']}")
    print("\nRecent bars:")
    print(tail_df[avail].round(2).to_string(index=False))
    return 0


def _cmd_screen(args: argparse.Namespace) -> int:
    try:
        payload = screen_us_stocks(
            universe=args.universe,
            symbols=args.symbols,
            strategy=args.strategy,
            expr=args.expr,
            period=args.period,
            interval=args.interval,
            top=args.top,
            source=args.source,
        )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(payload, indent=2))
    else:
        print(format_screen_markdown(payload))
    return 0


def _cmd_watchlist(args: argparse.Namespace) -> int:
    sub = args.watchlist_cmd
    store_path = watchlist_store.DEFAULT_WATCHLIST_PATH

    if sub == "groups":
        result = test_moomoo_connection(host=args.host, port=args.port, sdk=args.sdk)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif not result["ok"]:
            print(f"连接失败: {result['error']}", file=sys.stderr)
        else:
            print(
                f"## Moomoo OpenD 分组 ({result['sdk_used'] or '-'} · "
                f"{result['host']}:{result['port']})"
            )
            if not result["groups"]:
                print("(未发现分组)")
            for group in result["groups"]:
                print(f"- {group['group_name']} ({group['group_type'] or '-'})")
        return 0 if result["ok"] else 1

    if sub == "sync":
        settings = get_moomoo_settings()
        groups = args.groups if args.groups else settings["groups"]
        try:
            fetched = fetch_moomoo_watchlist(
                host=args.host,
                port=args.port,
                sdk=args.sdk,
                groups=groups,
                us_only=not args.all_markets,
                equities_only=not args.include_derivatives,
            )
        except (ConnectionError, RuntimeError, ValueError) as exc:
            print(f"同步失败: {exc}", file=sys.stderr)
            return 1
        saved = watchlist_store.save_synced_watchlist(
            fetched["groups"],
            sync_meta={
                "source": fetched.get("source", ""),
                "host": fetched.get("host", ""),
                "port": fetched.get("port", 0),
                "synced_at_utc": fetched.get("synced_at_utc", ""),
                "skipped": fetched.get("skipped", {}),
                "warnings": fetched.get("warnings", []),
            },
            replace=not args.append,
            store_path=store_path,
        )
        snapshot = watchlist_store.get_watchlist_snapshot(store_path=store_path)
        if args.json:
            print(
                json.dumps(
                    {"snapshot": snapshot, "sync": saved["last_sync"]},
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            print(watchlist_store.format_watchlist_markdown(snapshot, "ALL"))
        return 0

    if sub == "list":
        snapshot = watchlist_store.get_watchlist_snapshot(
            store_path=store_path, group=args.group or None
        )
        if args.json:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        else:
            print(watchlist_store.format_watchlist_markdown(snapshot, args.group or None))
        return 0

    if sub == "import":
        try:
            watchlist_store.import_manual_watchlist(
                args.group,
                args.symbols,
                replace=args.replace,
                store_path=store_path,
            )
        except ValueError as exc:
            print(f"导入失败: {exc}", file=sys.stderr)
            return 1
        snapshot = watchlist_store.get_watchlist_snapshot(store_path=store_path)
        if args.json:
            print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        else:
            print(watchlist_store.format_watchlist_markdown(snapshot, args.group or None))
        return 0

    return 1


def _source_list(raw: str | None) -> list[str] | None:
    if not raw:
        return None
    return [part.strip() for part in raw.split(",") if part.strip()]


def _summarize_news_result(result: dict) -> None:
    from tvdot.news_llm import get_news_llm_settings, summarize_news
    from tvdot.web_server import _is_llm_ready, _llm_complete_text, _news_llm_cfg

    cfg = _news_llm_cfg()
    if not _is_llm_ready(cfg):
        print("提示：未配置可用的大模型，已跳过中文摘要。", file=sys.stderr)
        return
    import asyncio

    summary = asyncio.run(
        summarize_news(
            result.get("items") or [],
            lambda system_prompt, messages: _llm_complete_text(cfg, system_prompt, messages),
            model_key=f"{cfg['provider']}:{cfg['model']}",
            max_items=get_news_llm_settings()["max_items"],
            cache_path=Path("outputs") / "news_llm_cache.json",
        )
    )
    if summary.get("error"):
        print(f"中文摘要失败: {summary['error']}", file=sys.stderr)
    else:
        print(
            f"中文摘要：更新 {summary.get('updated', 0)} 条，缓存 {summary.get('cached', 0)} 条。",
            file=sys.stderr,
        )


def _cmd_news(args: argparse.Namespace) -> int:
    if args.watchlist is not None:
        group = args.watchlist.strip() or None
        snapshot = watchlist_store.get_watchlist_snapshot(group=group)
        symbols = (snapshot.get("active_symbols") or snapshot.get("all_symbols") or [])[:20]
        if not symbols:
            print("本地自选股列表为空，请先同步或导入自选股。", file=sys.stderr)
            return 1
        import time

        payload: dict[str, object] = {}
        for index, symbol in enumerate(symbols):
            if index:
                time.sleep(0.5)
            try:
                result = fetch_news(
                    symbol,
                    args.days,
                    args.limit,
                    _source_list(args.sources),
                    refresh=args.refresh,
                    with_sentiment=True,
                )
            except Exception as exc:
                payload[symbol] = {"error": str(exc)}
                if not args.json:
                    print(f"## {symbol}\n- 拉取失败: {exc}")
                continue
            payload[symbol] = result
            if not args.json:
                print(f"## {symbol}")
                items = (result.get("items") or [])[:3]
                if not items:
                    print("- 暂无新闻")
                for item in items:
                    title = item.get("zh_headline") or item.get("headline") or ""
                    print(f"- {title} ({item.get('source') or '-'})")
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if not args.symbol:
        print("请提供股票代码，或使用 --watchlist [GROUP]。", file=sys.stderr)
        return 2
    symbol = args.symbol.strip().upper()
    result = fetch_news(
        symbol,
        args.days,
        args.limit,
        _source_list(args.sources),
        refresh=args.refresh,
        with_sentiment=True,
    )
    if args.zh:
        _summarize_news_result(result)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_news_markdown(result))
    return 0


def _cmd_social(args: argparse.Namespace) -> int:
    symbol = args.symbol.strip().upper()
    result = fetch_social(symbol, refresh=args.refresh)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(format_social_markdown(result))
    return 0


def _cmd_sentiment(args: argparse.Namespace) -> int:
    symbol = args.symbol.strip().upper()
    news_result = fetch_news(symbol, with_sentiment=True)
    social_result = fetch_social(symbol)
    index = build_sentiment_index(
        news_result.get("items") or [],
        social_result.get("posts") or [],
        social_result.get("metrics"),
    )
    payload = {"symbol": symbol, "sentiment_index": index}
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    value = index.get("value")
    display = f"{value} / 100（{index.get('label')}）" if value is not None else "样本不足"
    print(f"## {symbol} 情绪指数（参考）")
    print(f"- 综合：{display}")
    news_block = index.get("news") or {}
    social_block = index.get("social") or {}
    print(
        f"- 新闻子指数：{news_block.get('value') if news_block.get('value') is not None else '样本不足'}"
        f"（样本 {news_block.get('count', 0)}）"
    )
    print(
        f"- 社交子指数：{social_block.get('value') if social_block.get('value') is not None else '样本不足'}"
        f"（样本 {social_block.get('count', 0)}）"
    )
    print(f"> {index.get('disclaimer')}")
    return 0


def _cmd_watchlist_monitor(args: argparse.Namespace) -> int:
    try:
        report = monitor_watchlist(
            group=args.group,
            strategy=args.strategy,
            expr=args.expr,
            interval=args.interval,
            top=args.top,
            cooldown_minutes=args.cooldown_minutes,
            preview=args.preview,
            state_path=args.state,
        )
    except (ValueError, SyntaxError) as exc:
        print(f"筛选配置错误: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(sanitize_records([report])[0], ensure_ascii=False, indent=2))
    else:
        print(format_watchlist_monitor(report))
    return int(report["status"] == "data_unavailable")


def _cmd_alert(args: argparse.Namespace) -> int:
    sub = args.alert_cmd
    if sub == "init":
        path = init_alerts_config(args.config, overwrite=args.force)
        print(f"Initialized alert config: {path}")
        return 0
    if sub == "list":
        cfg = load_alerts_config(args.config)
        print(json.dumps(cfg, indent=2))
        return 0
    if sub == "add":
        rule = add_alert_rule(
            config_path=args.config,
            symbol=args.symbol,
            condition=args.condition,
            threshold=args.threshold,
            interval=args.interval,
            note=args.note,
            rule_id=args.id,
        )
        print(f"Added rule: {json.dumps(rule)}")
        return 0
    if sub == "remove":
        ok = remove_alert_rule(args.config, args.id)
        if not ok:
            print(f"Rule not found: {args.id}", file=sys.stderr)
            return 1
        print(f"Removed rule: {args.id}")
        return 0
    if sub == "check":
        report = check_alerts(
            config_path=args.config,
            state_path=args.state,
            force=args.force,
            render_charts=args.chart,
            output_dir=args.out,
        )
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(format_alerts_markdown(report))
        return 0
    return 1


def _cmd_backtest(args: argparse.Namespace) -> int:
    res = run_backtest(
        symbol=args.symbol,
        strategy=args.strategy,
        period=args.period,
        interval=args.interval,
        cash=args.cash,
        commission=args.commission,
        optimize=args.optimize,
        output_dir=args.out,
    )
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(format_backtest_markdown(res))
    return 0


def _cmd_analyze(args: argparse.Namespace) -> int:
    tfs = [x.strip() for x in args.timeframes.split(",") if x.strip()]
    report = analyze_symbol(
        symbol=args.symbol,
        timeframes=tfs,
        render_chart=args.chart,
        output_dir=args.out,
    )
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(format_analysis_markdown(report))
    return 0


def _cmd_web(args: argparse.Namespace) -> int:
    import os
    import threading
    import time
    import webbrowser

    import uvicorn

    url = f"http://{args.host}:{args.port}"
    if args.open:
        def _open_browser():
            time.sleep(1.2)
            webbrowser.open(url)
        threading.Thread(target=_open_browser, daemon=True).start()

    if args.host not in {"127.0.0.1", "localhost", "::1"} or not args.port:
        uvicorn.run("tvdot.web_server:app", host=args.host, port=args.port, reload=False)
        return 0

    from tvdot.web_server import app

    server = uvicorn.Server(uvicorn.Config(app, host=args.host, port=args.port, proxy_headers=False))
    app.state.local_server = server
    server.run()
    if getattr(app.state, "restart_requested", False):
        # Start a fresh interpreter after lifespan cleanup and socket closure.
        os.execv(sys.executable, [
            sys.executable, "-m", "tvdot.cli", "web",
            "--host", args.host, "--port", str(args.port),
        ])
    return 0


def _cmd_shuji(args: argparse.Namespace) -> int:
    if getattr(args, "shuji_cmd", None) != "subscribe":
        return 2
    settings = get_news_settings()
    api_key = shuji_feed.resolve_api_key(settings)
    if not api_key:
        print("未配置 RADAR_API_KEY 或 SHUJI_API_KEY，无法订阅薯鸡实时新闻。", file=sys.stderr)
        return 1

    def emit(record: shuji_feed.ShujiRecord) -> None:
        if args.json:
            payload = {
                "id": record.id,
                "grp": record.grp,
                "source": record.source,
                "title": record.title,
                "summary": record.summary,
                "url": record.url,
                "published_at": record.published.isoformat().replace("+00:00", "Z"),
                "first_seen_at": record.first_seen.isoformat().replace("+00:00", "Z"),
                "lang": record.lang,
                "halt_symbol": record.halt_symbol,
            }
            print(json.dumps(payload, ensure_ascii=False), flush=True)
        else:
            stamp = record.published.strftime("%Y-%m-%d %H:%M:%S UTC")
            print(f"[{stamp}] {record.title} · {record.source}", flush=True)

    def notice(message: str) -> None:
        print(message, file=sys.stderr, flush=True)

    try:
        shuji_feed.subscribe(
            api_key,
            emit,
            last_event_id=args.last_event_id,
            max_events=args.max_events,
            on_notice=notice,
        )
    except KeyboardInterrupt:
        return 130
    except (
        shuji_feed.ShujiNotConfigured,
        shuji_feed.ShujiAuthError,
        shuji_feed.ShujiUnavailable,
        shuji_feed.ShujiResponseError,
    ) as exc:
        print(f"薯鸡实时订阅已停止：{exc}", file=sys.stderr)
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tvdot",
        description="US Stock TradingView-Replacement CLI for ChatGPT Dot",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    # chart
    p_chart = sub.add_parser("chart", help="Render TradingView-style PNG and/or interactive HTML chart")
    p_chart.add_argument("symbol", help="US ticker symbol (e.g. NVDA, AAPL, SPY)")
    p_chart.add_argument("--period", default="6mo", help="Lookback period (default: 6mo)")
    p_chart.add_argument("--interval", default="1d", help="Bar interval: 5m, 15m, 1h, 1d, 1wk (default: 1d)")
    p_chart.add_argument("--overlays", default="EMA20,EMA50,SMA200,BB,SUPERTREND", help="Comma-separated overlays")
    p_chart.add_argument("--subplots", default="RSI,MACD", help="Comma-separated subplots: RSI,MACD,KDJ,ADX")
    p_chart.add_argument("--format", choices=["both", "png", "html"], default="both")
    p_chart.add_argument("--html-engine", choices=["lightweight", "plotly"], default="lightweight")
    p_chart.add_argument("--source", choices=["auto", "moomoo", "alpaca", "yfinance"], default=None)
    p_chart.add_argument("--prepost", action="store_true", default=False, help="Include pre/post-market bars")
    p_chart.add_argument("--out", default="outputs", help="Output directory")
    p_chart.set_defaults(func=_cmd_chart)

    # indicators
    p_ind = sub.add_parser("indicators", help="Compute 20+ technical indicators & composite score")
    p_ind.add_argument("symbol")
    p_ind.add_argument("--period", default="6mo")
    p_ind.add_argument("--interval", default="1d")
    p_ind.add_argument("--tail", type=int, default=10)
    p_ind.add_argument("--json", action="store_true")
    p_ind.add_argument("--source", choices=["auto", "moomoo", "alpaca", "yfinance"], default=None)
    p_ind.add_argument("--prepost", action="store_true", default=False, help="Include pre/post-market bars")
    p_ind.set_defaults(func=_cmd_indicators)

    # screen
    p_scr = sub.add_parser("screen", help="Screen US stocks by preset strategy or custom expression")
    p_scr.add_argument(
        "--universe",
        default="us_top50",
        help=(
            "Universe preset (us_top50/mag7/semis/etfs), watchlist, or "
            "watchlist:<group_name> (default: us_top50)"
        ),
    )
    p_scr.add_argument("--symbols", help="Comma-separated tickers (overrides --universe)")
    p_scr.add_argument("--strategy", choices=list(STRATEGIES.keys()), default="all")
    p_scr.add_argument("--expr", help='Safe filter expression, e.g. "RSI < 35 and CLOSE > SMA200"')
    p_scr.add_argument("--period", default="1y")
    p_scr.add_argument("--interval", default="1d")
    p_scr.add_argument("--top", type=int, default=15)
    p_scr.add_argument("--source", choices=["yfinance", "tvscreener"], default="yfinance")
    p_scr.add_argument("--json", action="store_true")
    p_scr.set_defaults(func=_cmd_screen)

    # watchlist
    p_wl = sub.add_parser("watchlist", help="Sync and manage local Moomoo watchlists")
    wl_sub = p_wl.add_subparsers(dest="watchlist_cmd", required=True)

    p_wl_groups = wl_sub.add_parser("groups", help="List Moomoo OpenD watchlist groups")
    p_wl_groups.add_argument("--host", default=None, help="OpenD host (default: MOOMOO_HOST)")
    p_wl_groups.add_argument("--port", type=int, default=None, help="OpenD port (default: MOOMOO_PORT)")
    p_wl_groups.add_argument("--sdk", choices=["moomoo", "auto", "futu"], default=None)
    p_wl_groups.add_argument("--json", action="store_true")
    p_wl_groups.set_defaults(func=_cmd_watchlist)

    p_wl_sync = wl_sub.add_parser("sync", help="Pull watchlists from Moomoo OpenD into local cache")
    p_wl_sync.add_argument("--host", default=None, help="OpenD host (default: MOOMOO_HOST)")
    p_wl_sync.add_argument("--port", type=int, default=None, help="OpenD port (default: MOOMOO_PORT)")
    p_wl_sync.add_argument("--sdk", choices=["moomoo", "auto", "futu"], default=None)
    p_wl_sync.add_argument(
        "--group",
        dest="groups",
        action="append",
        default=None,
        help="Sync only this group (repeatable; default: MOOMOO_GROUPS or all)",
    )
    p_wl_sync.add_argument("--all-markets", action="store_true", help="Keep non-US markets")
    p_wl_sync.add_argument(
        "--include-derivatives",
        action="store_true",
        help="Keep options/indexes in addition to stocks/ETFs",
    )
    p_wl_sync.add_argument("--append", action="store_true", help="Merge into existing local groups")
    p_wl_sync.add_argument("--json", action="store_true")
    p_wl_sync.set_defaults(func=_cmd_watchlist)

    p_wl_list = wl_sub.add_parser("list", help="Show the local watchlist cache")
    p_wl_list.add_argument("--group", default="", help="Group name (default: active group)")
    p_wl_list.add_argument("--json", action="store_true")
    p_wl_list.set_defaults(func=_cmd_watchlist)

    p_wl_import = wl_sub.add_parser("import", help="Import manually pasted tickers or CSV")
    p_wl_import.add_argument("--group", default=watchlist_store.DEFAULT_MANUAL_GROUP)
    p_wl_import.add_argument("--symbols", required=True, help="Tickers or CSV text")
    p_wl_import.add_argument("--replace", action="store_true", help="Replace the target group")
    p_wl_import.add_argument("--json", action="store_true")
    p_wl_import.set_defaults(func=_cmd_watchlist)

    p_wl_monitor = wl_sub.add_parser("monitor", help="Scan watchlists for new intraday alerts")
    p_wl_monitor.add_argument("--group", default=watchlist_store.ALL_GROUPS)
    p_wl_monitor.add_argument("--strategy", choices=STRATEGIES, default=DEFAULT_STRATEGY)
    p_wl_monitor.add_argument("--expr", help="Additional filter expression; use --strategy all for expression only")
    p_wl_monitor.add_argument("--interval", choices=INTERVALS, default="15m")
    p_wl_monitor.add_argument("--top", type=int, default=10)
    p_wl_monitor.add_argument("--cooldown-minutes", type=float, default=60)
    p_wl_monitor.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH)
    p_wl_monitor.add_argument("--preview", action="store_true", help="Preview the latest session without updating state")
    p_wl_monitor.add_argument("--json", action="store_true")
    p_wl_monitor.set_defaults(func=_cmd_watchlist_monitor)

    # news
    p_news = sub.add_parser("news", help="Aggregate Yahoo/Finnhub/Google/SEC/薯鸡 news for a US stock")
    p_news.add_argument("symbol", nargs="?", help="US ticker symbol (e.g. NVDA)")
    p_news.add_argument("--days", type=int, default=None, help="Lookback days (default: NEWS_DEFAULT_DAYS, max 30)")
    p_news.add_argument("--limit", type=int, default=None, help="Max merged items (default: NEWS_DEFAULT_LIMIT)")
    p_news.add_argument("--sources", default=None, help="Comma-separated sources: yahoo,finnhub,google,sec,shuji")
    p_news.add_argument("--refresh", action="store_true", help="Bypass cache")
    p_news.add_argument("--zh", action="store_true", help="Generate Chinese summaries with the configured LLM")
    p_news.add_argument("--watchlist", nargs="?", const="", default=None, metavar="GROUP", help="Fetch top 3 headlines for up to 20 watchlist symbols")
    p_news.add_argument("--json", action="store_true")
    p_news.set_defaults(func=_cmd_news)

    # social
    p_social = sub.add_parser("social", help="Fetch Reddit social sentiment for a US stock")
    p_social.add_argument("symbol")
    p_social.add_argument("--refresh", action="store_true")
    p_social.add_argument("--json", action="store_true")
    p_social.set_defaults(func=_cmd_social)

    # sentiment
    p_sent = sub.add_parser("sentiment", help="Build the independent news + social sentiment index")
    p_sent.add_argument("symbol")
    p_sent.add_argument("--json", action="store_true")
    p_sent.set_defaults(func=_cmd_sentiment)

    # alert
    p_al = sub.add_parser("alert", help="Manage and evaluate scheduled US stock alert rules")
    al_sub = p_al.add_subparsers(dest="alert_cmd", required=True)

    p_al_init = al_sub.add_parser("init", help="Create default alerts.json")
    p_al_init.add_argument("--config", default="alerts.json")
    p_al_init.add_argument("--force", action="store_true")
    p_al_init.set_defaults(func=_cmd_alert)

    p_al_list = al_sub.add_parser("list", help="List alert rules")
    p_al_list.add_argument("--config", default="alerts.json")
    p_al_list.set_defaults(func=_cmd_alert)

    p_al_add = al_sub.add_parser("add", help="Add an alert rule")
    p_al_add.add_argument("symbol")
    p_al_add.add_argument("--condition", required=True, choices=sorted(SUPPORTED_CONDITIONS))
    p_al_add.add_argument("--threshold", type=float, default=None)
    p_al_add.add_argument("--interval", default="1d")
    p_al_add.add_argument("--note", default="")
    p_al_add.add_argument("--id", default=None)
    p_al_add.add_argument("--config", default="alerts.json")
    p_al_add.set_defaults(func=_cmd_alert)

    p_al_rm = al_sub.add_parser("remove", help="Remove an alert rule by id")
    p_al_rm.add_argument("id")
    p_al_rm.add_argument("--config", default="alerts.json")
    p_al_rm.set_defaults(func=_cmd_alert)

    p_al_chk = al_sub.add_parser("check", help="Evaluate all enabled alerts")
    p_al_chk.add_argument("--config", default="alerts.json")
    p_al_chk.add_argument("--state", default="alert_state.json")
    p_al_chk.add_argument("--force", action="store_true", help="Ignore cooldown deduplication")
    p_al_chk.add_argument("--chart", action="store_true", help="Render PNG charts for triggered alerts")
    p_al_chk.add_argument("--out", default="outputs")
    p_al_chk.add_argument("--json", action="store_true")
    p_al_chk.set_defaults(func=_cmd_alert)

    # backtest
    p_bt = sub.add_parser("backtest", help="Backtest trading strategies on US equities")
    p_bt.add_argument("symbol")
    p_bt.add_argument("--strategy", choices=BACKTEST_STRATEGIES, default="ema_cross")
    p_bt.add_argument("--period", default="2y")
    p_bt.add_argument("--interval", default="1d")
    p_bt.add_argument("--cash", type=float, default=10000.0)
    p_bt.add_argument("--commission", type=float, default=0.001)
    p_bt.add_argument("--optimize", action="store_true", help="Grid-search best parameters for Sharpe Ratio")
    p_bt.add_argument("--out", default="outputs")
    p_bt.add_argument("--json", action="store_true")
    p_bt.set_defaults(func=_cmd_backtest)

    # analyze
    p_an = sub.add_parser("analyze", help="Generate multi-timeframe AI agent trading briefing")
    p_an.add_argument("symbol")
    p_an.add_argument("--timeframes", default="1wk,1d,1h")
    p_an.add_argument("--chart", action="store_true", help="Also generate 1d PNG chart")
    p_an.add_argument("--out", default="outputs")
    p_an.add_argument("--json", action="store_true")
    p_an.set_defaults(func=_cmd_analyze)

    # shuji realtime subscription (independent CLI entry; never persists messages)
    p_shuji = sub.add_parser("shuji", help="薯鸡 Bot realtime news subscription (SSE, reconnect, no storage)")
    shuji_sub = p_shuji.add_subparsers(dest="shuji_cmd", required=True)
    p_shuji_sub = shuji_sub.add_parser(
        "subscribe", help="Keep a long-lived SSE subscription with heartbeat handling and Last-Event-ID resume"
    )
    p_shuji_sub.add_argument(
        "--last-event-id", type=int, default=None, help="Resume after this event id (default: latest only)"
    )
    p_shuji_sub.add_argument("--json", action="store_true", help="Print one JSON object per line")
    p_shuji_sub.add_argument(
        "--max-events", type=int, default=None, help="Stop after N processed records (debugging/testing)"
    )
    p_shuji_sub.set_defaults(func=_cmd_shuji)

    # web
    p_web = sub.add_parser("web", help="Launch local TradingView-style Web Workstation + AI Agent")
    p_web.add_argument("--host", default="127.0.0.1")
    p_web.add_argument("--port", type=int, default=7860)
    p_web.add_argument("--open", action="store_true", help="Open browser automatically")
    p_web.set_defaults(func=_cmd_web)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
