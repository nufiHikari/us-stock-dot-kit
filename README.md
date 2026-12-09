# us-stock-dot-kit (QuantDesk Pro)

专为**本地电脑交互式看盘**与 **ChatGPT Dot 云端自动化**打造的美股 TradingView 替代工具套件，整合了 `https://hft.md/tradingview/` 清单中最适合美股的免费开源组件（`yfinance` + TradingView 开源 `Lightweight Charts` + `Plotly` + `matplotlib` + `backtesting.py` + `FastAPI` + `FastMCP`）。

## 一、本地电脑直接打开 Web 看盘工作台（推荐）

无需注册任何账号，一键启动后浏览器打开即可获得 **TradingView 风格 K 线图 + 22+ 技术指标 + 选股 + 回测 + 定时预警 + 右侧 AI Agent 辅助看盘**：

```bash
cd /Volumes/1/Project/us-stock-dot-kit
./start_web.sh
# 或指定自动打开浏览器：
./start_web.sh --open
```

启动后访问：<http://127.0.0.1:7860>

- **交互式 K 线与指标**：TradingView Lightweight Charts 引擎，支持 `1m / 2m / 3m / 5m / 15m / 30m / 1h / 2h / 4h / 1d / 1wk / 1mo / 3mo` 完整周期切换、盘前盘后开关、自动刷新、实时十字线 OHLCV 读数，以及 `EMA9/20/50`、`SMA20/50/200`、`VWAP`、`布林带 BB`、`Keltner`、`SuperTrend`、`Donchian`、`Ichimoku`、`Pivot 支撑阻力` 一键叠加；底部联动同步缩放 `RSI`、`MACD`、`KDJ`、`ADX`、`ATR`、`MFI`、`OBV` 副图。
- **双行情数据源（免费突破 60 天分钟线限制）**：默认使用免 Key 的 Yahoo Finance（`1m` 最长 7 天、`5m–30m` 最长 60 天、`1h–4h` 最长 2 年）；如需查看**多年 `1m/5m/15m/30m` 历史 K 线**，可在顶栏「**行情: Yahoo**」中填入免费的 **Alpaca Paper Trading** API Key & Secret（无需入金，或在 `.env` 配置 `ALPACA_API_KEY` / `ALPACA_API_SECRET`）。
- **内置工具面板**：多周期共振诊断、并发美股选股器（支持安全表达式）、`backtesting.py` 策略回测与收益曲线、后台自动定时预警（支持 macOS 桌面弹窗通知）。
- **右侧 AI Agent Copilot**：自动调用三周期指标/选股/回测/预警工具流式回答；无 Key 时自动使用本地量化规则引擎输出报告，点击右上角「**模型设置**」可随时配置 OpenAI / Gemini / Claude / DeepSeek / 本地 Ollama（自动持久化到 `.env`）。

---

## 二、命令行 CLI 与 ChatGPT Dot 集成

```bash
uv sync   # 或 pip install -e .
tvdot --help
```

- `tvdot web`：启动本地 Web 看盘工作台（默认 `http://127.0.0.1:7860`）
- `tvdot chart`：生成 TradingView 风格 PNG 与独立可交互 HTML
- `tvdot indicators`：计算 20+ 技术指标与 `-100..+100` 综合评分
- `tvdot screen`：并发美股选股与安全 AST 表达式筛选
- `tvdot alert`：管理并检查 `alerts.json` 定时预警规则
- `tvdot backtest`：运行策略回测与参数寻优
- `tvdot analyze`：生成周线/日线/小时线多周期共振简报
- `tvdot watchlist groups|sync|list|import`：同步 / 查看 / 手动导入 Moomoo 自选股
- `python -m tvdot.mcp_server`：部署为远程 HTTPS MCP 服务接入 ChatGPT Custom Connector

### Moomoo 自选股同步（可选、单向只读）

Moomoo 自选股通过本机或局域网运行的 **Moomoo OpenD**（默认 `127.0.0.1:11111`）拉取，仅做单向只读同步，不会修改原账户自选列表。未安装 OpenD / SDK 时，Web 工作台、CLI、MCP 与本地缓存仍可正常使用，并可手动粘贴代码或导入 CSV。

```bash
# 1. 安装可选 SDK（未安装也不影响其他功能）
pip install "moomoo-api>=8.0.0"
# 或在 pyproject 项目中：pip install -e ".[moomoo]"

# 2. 启动 Moomoo OpenD 后同步与查看
tvdot watchlist groups
tvdot watchlist sync --json
tvdot watchlist list
tvdot watchlist import --group "手动自选" --symbols "NVDA,US.BRK.B,SPY"

# 3. 选股器直接使用本地自选股
tvdot screen --universe watchlist
tvdot screen --universe "watchlist:美股核心"
```

配置项（写入 `.env`，也可在 Web「设置 → Moomoo OpenD」中修改）：
`MOOMOO_HOST`（默认 `127.0.0.1`）、`MOOMOO_PORT`（默认 `11111`）、`MOOMOO_SDK`（`moomoo|auto|futu`）、`MOOMOO_GROUPS`（逗号分隔分组名，留空=全部）、`MOOMOO_US_ONLY`（默认 `true`）、`MOOMOO_EQUITIES_ONLY`（默认 `true`，仅保留正股与 ETF）。

同步结果写入 `outputs/watchlists.json`，Web 顶栏快切、底部「自选股」Dock、选股池 `watchlist` / `watchlist:<分组>`、AI Copilot 自选股意图与 MCP `us_stock_watchlist` 工具均读取该本地缓存。

更多关于 ChatGPT Dot 的配置说明请见 [`DOT_SETUP_PROMPT.md`](./DOT_SETUP_PROMPT.md) 与 [`SKILL.md`](./SKILL.md)。
