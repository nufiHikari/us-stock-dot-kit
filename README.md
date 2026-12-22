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
- **右侧 AI Agent Copilot**：自动调用三周期指标/选股/回测/预警工具流式回答；无 Key 时自动使用本地量化规则引擎输出报告，点击右上角「**模型设置**」可随时配置 OpenAI / Gemini / Claude / DeepSeek / 本地 Ollama（自动持久化到 `.env`）。对话框内还可在**不修改全局配置**的前提下临时切换本机 **Antigravity / Codex** 或手动启用 **Claude Code 原生自主工具模式**。

### Copilot 本机 Antigravity / Codex 与 Claude Code 临时切换

右侧 Agent 对话框顶部的紧凑「**本次模型**」下拉提供 `跟随全局`（默认）、`Antigravity (本机)`、`Codex (本机)` 与 `Claude Code (原生工具)`。选择 `Claude Code (原生工具)` 时旁边会显示 **agy 模型** 下拉（默认 `gemini-4-neon-high`，复用本机 `agy models` 发现结果，支持本机 `agy` 提供的全部安全模型 ID，包括 `gemini-*` 与 `claude-*` 等）。选择只作用于当前页面发起的 `/api/agent/chat` 请求，不会改写 `.env` 或「模型设置」里的全局配置；重新打开页面后默认回到 `跟随全局`。

请求体新增可选 `provider` 与 `harness_model` 字段：`provider` 仅接受白名单 `openai`、`gemini`、`anthropic`、`antigravity`、`codex`、`claude-code`，其他值直接返回 `400`，不会启动子进程；`harness_model` 仅用于 `claude-code` 模式，省略或为空时使用 `gemini-4-neon-high`，仅接受通用安全模型 ID（小写字母开头、含 `-` 分隔、最长 64 字符，拒绝裸别名、空白、大写或路径/注入字符），不合法同样返回 `400`。`claude-code` 仅支持在对话框手动选择，不能保存为全局 `LLM_PROVIDER`。解析规则：

- 省略 / 为空 / 与全局 `LLM_PROVIDER` 相同：原样复用已有全局配置，包括模型、CLI 路径、推理强度、API Key / Base URL 与看图开关。
- 与全局 provider 不同：从该 provider 的默认值与自动 CLI 检测重新开始，**不带入**全局的 API Key、Base URL、CLI 路径、模型、推理强度或附加图表开关。例如全局是带 Key 的 OpenAI 时临时切到 Gemini 会因没有独立 Key 而回退规则引擎，不会借用 OpenAI 密钥。

除 Claude Code 外的临时切换仍会带入当前 `symbol`、`period`、`interval`、`trading_date`、历史对话及看盘工具上下文（三周期指标、价格行为 / VRVP / 情景、新闻与自选股等），保持多轮看盘连续性。Copilot 仅做分析：复用原有只读约束（Antigravity `--sandbox --disable-slash-commands`；Codex `--ephemeral -s read-only`、`approval_policy="never"`），不新增交易、下单、写文件或任意命令执行权限。

#### Claude Code 原生自主工具模式（仅手选，Claude Code 仅作 harness）

该模式只把 Claude Code 用作工具调用与多轮循环的 **harness**，**不直连 Anthropic API，不使用 Claude OAuth 或 Anthropic API Key**。真实推理由本机已登录的 Antigravity CLI（`agy`）提供的模型完成（支持 `agy models` 返回的全部安全模型，如 `gemini-*`、`claude-opus-5-5-*`、`claude-sonnet-5-5-*` 等，默认 `gemini-4-neon-high`）：Web 服务通过 `tvdot.claude_gateway.harness_gateway(model)` 启动仅监听 `127.0.0.1` 的临时网关，把轮次内临时 token 和网关地址注入 `claude` 子进程环境，并用 `--bare --model <所选 agy 模型>` 启动。子进程会清除代理环境变量、禁用非必要流量、只携带网关 env，不会回退到直连 Anthropic API 或 Claude OAuth。单轮总超时为 300 秒。

运行前提：在运行 Web 服务的机器上安装 `claude`、`agy` 与 `pip install "mcp>=1.6,<2"`，并在终端运行 `agy` 完成登录。`/api/llm/config` 的 `claude_harness.available` 只检测安装情况，**不等于已登录**。请只在可信的本机环境使用，不要把未鉴权的服务暴露到公网。

展开「研究工作区」可查看 Claude Code 版本并执行「本机兼容性测试」。服务首次使用、CLI 文件或 Claude Code 版本变化后，会自动运行同一测试：以模拟推理请求调用隔离的 MCP 指标工具，验证随机标记能经 Claude Code 返回下一轮。测试不用真实行情、不调用本机 agy 推理，也不验证账号额度；未通过时阻止该模式运行。版本由用户在终端升级，不会自动开放新工具。当前限制为三个只读工具，未启用 Claude Code 的第三方插件、原生 Skills、子代理或跨轮会话持久化。

研究模板为附加到本轮问题的分析指引。偏好在填写后随 Claude Code 模式的请求发送给本机 agy 模型，点「保存偏好」才会存入当前浏览器的本地存储；清空并保存可移除它，但不会删除已有对话或导出文件。可将当前交易日的全部对话导出为 Markdown。不同模型共享同一交易日历史，切换模型前请注意其中的敏感内容。

例如，问「比较 NVDA 和 AMD 的日线强弱，结合近期新闻解释差异」。系统不按关键词预先跑分析，而由 Claude Code harness 决定要查哪些指标和新闻。看板标的、周期、交易日、当前问题、最近最多 6 条同日对话（含其他模式产生的内容）和调用工具得到的结果会发往本机 Antigravity（`agy`）推理网关。请勿在对话中粘贴密钥等敏感信息。

原生模式禁用内置工具（Bash/文件/编辑等），仅开放指标分析与新闻相关的只读量化分析能力，不包含交易、下单或任意命令执行权限。请求仍使用原有 SSE `step` / `delta` / `done` 事件并写入当前美股交易日会话存储；客户端断开时关闭 harness 异步流。若运行环境缺失、`agy` 未登录/网关不可用或运行失败，SSE 发送 `provider_error`（`unavailable` / `failed`）和通用中文错误提示，并结束本轮；**不会回退到直连 Claude OAuth、原规则引擎或预计算流程，也不会把底层异常文本返回给浏览器**。

**检测到 CLI ≠ 已登录。** `/api/llm/config` 的 `detected_agents[].available` 与界面中的「已检测到」只表示找到了可执行文件；对话框和模型设置均明确显示「登录未验证」，不会把检测结果当作已登录。只有真实调用 / 「测试连接」才能验证登录态：原有模型 provider 鉴权失败时 SSE 会发送 `provider_error`（`code: "not_logged_in"`）并明确输出「未登录或登录已失效」，其他异常输出「调用失败」，同时按既有逻辑降级为本地量化规则报告；测试连接失败同样会显示未登录原因。配置切换本身不会自动登录或修改 CLI 登录态。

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
- `tvdot watchlist groups|sync|list|import|monitor`：同步、管理和盘中筛选自选股
- `tvdot news SYMBOL`：聚合 Yahoo / Finnhub / Google News / SEC / 薯鸡新闻与公告（`--zh` 可调用大模型生成中文摘要）
- `tvdot social SYMBOL`：读取 Reddit 社交舆情热帖与提及指标
- `tvdot sentiment SYMBOL`：输出独立情绪指数（仅供参考，不计入技术评分）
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

Web「设置 → Moomoo OpenD」提供零命令行 3 步向导：自动探测并一键启动本机 OpenD（GUI/CLI）、一键安装 `moomoo-api`、自动轮询网关状态、可视化勾选自选分组并一键同步。同步引擎默认只拉取全部**自定义分组 + 1 个美股兜底系统分组**（留空 `MOOMOO_GROUPS` 即启用），并内置 9 次/31 秒滑动窗口限频与自动退避重试；同步日志支持展开/收起，避免数百只新增代码刷屏。**本工具不采集或保存任何 Moomoo 账号密码**，登录只在官方 OpenD 桌面窗口完成。

底部「自选股」Dock 还提供**每 15 分钟后台定时同步**（默认开启，可在工具栏勾选「定时同步」并选择 5/15/30/60/120 分钟）：后台循环每 30 秒检查一次是否到期，OpenD/SDK 不可达时静默跳过并保留本地 `watchlists.json` 缓存，只有真正同步成功才刷新计时；手动点击「↻ 同步 Moomoo」也会重置下一轮计时。定时同步与手动同步共享互斥锁，重复触发会返回 HTTP 409 而不会覆盖正在进行的进度。

配置项（写入 `.env`，也可在 Web「设置 → Moomoo OpenD」中修改）：
`MOOMOO_HOST`（默认 `127.0.0.1`）、`MOOMOO_PORT`（默认 `11111`）、`MOOMOO_SDK`（`moomoo|auto|futu`）、`MOOMOO_GROUPS`（逗号分隔分组名，留空=全部）、`MOOMOO_US_ONLY`（默认 `true`）、`MOOMOO_EQUITIES_ONLY`（默认 `true`，仅保留正股与 ETF）、`MOOMOO_OPEND_PATH`（OpenD 可执行文件路径，留空自动探测）、`MOOMOO_OPEND_MODE`（默认 `gui`，可选 `gui|cli|auto`）、`MOOMOO_INCLUDE_SYSTEM_GROUPS`（默认 `false`，仅同步自定义分组 + 美股兜底；设为 `true` 才同步全部系统分组）、`MOOMOO_WATCHLIST_AUTO_SYNC`（默认 `true`，是否开启后台定时同步）、`MOOMOO_WATCHLIST_SYNC_INTERVAL_MINUTES`（默认 `15`，自动同步间隔分钟，安全限制在 `1..1440`）。

同步结果写入 `outputs/watchlists.json`，Web 顶栏快切、底部「自选股」Dock、选股池 `watchlist` / `watchlist:<分组>`、AI Copilot 自选股意图与 MCP `us_stock_watchlist` 工具均读取该本地缓存。

### 自选股盘中筛选与 Dot 推送

```bash
# 盘外也能预览最近可用交易时段，预览不占用推送冷却时间
tvdot watchlist monitor --group "美股核心" --preview

# 定时任务入口。筛选所有分组的美股和 ETF，默认用 15 分钟 K 线筛选放量突破
tvdot watchlist monitor

# 仅按自定义表达式筛选一个分组
tvdot watchlist monitor --group "美股核心" --interval 15m \
  --strategy all --expr "RSI < 35 and VOL_RATIO > 1.5"
```

每次扫描重新读取当前缓存。监控按纽约证券交易所日历处理节假日、提前收盘和夏令时，只检查当前常规交易时段内最近收完的 K 线。支持 `5m`、`15m`、`30m` 周期。指定预设策略和 `--expr` 时需同时满足两项。结果按技术评分排序，每轮最多推送 10 只，可用 `--top` 调整。

同一分组、周期、筛选条件和标的共享去重记录。同一根 K 线只报一次，持续命中默认至少间隔 60 分钟，可用 `--cooldown-minutes` 调整。定时任务需要保留 `outputs/watchlists.json` 和 `outputs/watchlist_monitor.sqlite3`，并在后续运行读取同一份文件。CLI 可用 `--state` 指定持久化状态文件。批量行情沿用 Alpaca / Yahoo，数据可能延迟，推送中会显示来源与实际 K 线时间。

按 [Dot 配置指南](./DOT_SETUP_PROMPT.md#给已部署的项目添加自选股盘中推送) 配置定时推送。空结果以 `NO_WATCHLIST_ALERTS` 开头，全部标的行情不可用时以 `WATCHLIST_SCAN_FAILED` 开头并返回非零退出码。远程 MCP 部署也可调用 `us_stock_watchlist_monitor`。

### Moomoo OpenD LV2 K 线数据源与实时推送（可选）

除自选股同步外，Moomoo OpenD 还可作为**看盘 / 预警的优先 K 线数据源**：通过 `get_cur_kline` 与实时推送获取美股正股 / ETF 行情，**看盘与预警不消耗 30 天历史 K 线额度**，仅在需要更长历史时自动用 `request_history_kline` 回补（内置 55 次 / 31 秒限频、分页上限与 5 分钟历史缓存）。Web 主图在具备实时权限（`LV1/LV2/LV3/SF`）且开启 SSE 时会通过 `/api/chart-stream` 增量更新最后一根 K 线。

按调用场景自动分流，保护 Moomoo 额度：

- `interactive`（默认）：Web 看盘、多周期简报、AI Agent 上下文、单股分析/回测、CLI 画图/指标、MCP 单股工具 → 优先 Moomoo OpenD，失败自动回退 Alpaca → Yahoo。
- `alert`：定时/手动预警评估 → 优先 Moomoo OpenD。
- `batch`：批量选股器**强制绕开 Moomoo**，改走 Alpaca → Yahoo，并在结果 `note` 中提示额度保护。
- 非美股特殊符号（加密 `*-USD`、指数 `^*`、期货/外汇含 `=`、`HK.`/`SH.` 等非美前缀、OCC 期权代码）即使在 `interactive`/`alert` 下也会自动跳过 Moomoo。

配置项（写入 `.env`，也可在 Web「设置 → 行情数据源」中修改）：
`DATA_SOURCE`（`auto|moomoo|alpaca|yfinance`，默认 `auto`）、`MOOMOO_KLINE_ENABLED`（默认 `true`）、`MOOMOO_KLINE_AUTYPE`（`qfq|hfq|none`，默认 `qfq`）、`MOOMOO_KLINE_SESSION`（`eth|all`，默认 `eth`）、`MOOMOO_KLINE_MAX_SUBS`（`5..200`，默认 `40` 本地订阅软上限）、`MOOMOO_KLINE_STREAM`（默认 `true`，Web 主图 SSE 实时推送）。

CLI 单股画图与指标可直接指定数据源与时段：

```bash
tvdot chart NVDA --interval 15m --period 5d --source moomoo --prepost
tvdot indicators SPY --interval 15m --source auto --prepost --json
```

未安装 SDK 或 OpenD 未启动时，上述配置不会阻塞 Web / CLI / MCP，系统会按路由矩阵自动使用 Alpaca 或 Yahoo Finance。

## 三、新闻资讯与社交舆情

Web 底部 Dock 新增「新闻资讯」Tab（新闻 / 公告 / Reddit 舆情），右侧 HUD 新增「情绪指数（参考）」与「最新要闻」卡片；CLI、MCP 与 AI Copilot 共用同一套数据与格式。

### 数据源

| 来源 | 配置 | 说明 |
| :--- | :--- | :--- |
| Yahoo Finance | 无需 Key | `yfinance.Ticker(symbol).news`，兼容新旧返回结构 |
| Finnhub | `FINNHUB_API_KEY` | 官方 company-news，内置 55 次/60 秒限频 |
| Google News RSS | 无需 Key；`NEWS_GOOGLE_ZH=true` 额外抓中文 | RSS 解析，缓存至少 600 秒 |
| SEC EDGAR | `SEC_USER_AGENT`（建议含邮箱） | 8-K/10-Q/10-K 等公告，8-K items 映射中文标题；未配置时使用默认 UA 并在 meta 提示 |
| 薯鸡 Bot（可选） | `RADAR_API_KEY`（优先）或兼容的 `SHUJI_API_KEY`；`SHUJI_MODE`（`sse|rag`）；`SHUJI_MAX_ITEMS`（默认 12） | 默认 `sse`：官方 SSE（`/api/v1/news/stream/`）本地缓冲过滤；显式 `rag`：按需 POST `/api/v1/rag/search/`（需开启 AI 的 Key），不自动回退；无 Key 时零请求 |

新闻聚合只保存标题、源自带摘要、链接与元数据，**不抓取或存储文章正文**。所有请求遇到 `401/403/429` 或 Cloudflare/验证页会直接标记该源为 `unavailable`，**不重试、不伪造 UA、不绕过访问控制**；本期不实现 X/Twitter、StockTwits 与 xAI 适配器（设置页只展示「后续支持」占位）。

### 薯鸡 Bot 中文快讯（可选）

**跨设备使用**：密钥和代理配置不随 Git 同步，请在每台电脑分别设置。Ubuntu 上，薯鸡 SSE 和 RAG 优先使用 `HTTPS_PROXY` / `ALL_PROXY`，遵守 `NO_PROXY`；未指定代理时会尝试读取 GNOME 的手动 HTTPS 代理。macOS 保留 HTTPX 原有网络设置，不调用 `gsettings`。若终端启动时需要指定代理，可运行 `HTTPS_PROXY=http://127.0.0.1:端口 ./start_web.sh`（替换为本机实际端口，仅对这次启动的进程生效）。

在 <https://la-1.kano520.com/api-key/> 创建密钥后写入 `.env`（或在 Web「设置 → 新闻与舆情」勾选「薯鸡 Bot 中文快讯」并填入 Key）：

```bash
RADAR_API_KEY=radar_xxx   # 优先读取；兼容旧 SHUJI_API_KEY
# SHUJI_API_KEY=etr_xxx
SHUJI_MODE=sse            # sse（默认，兼容旧行为）| rag（按需检索，需开启 AI 的 Key）
SHUJI_MAX_ITEMS=12        # 单源最多条数，1-50；RAG 请求 limit 会限在 1-15
```

**模式 1（默认）`SHUJI_MODE=sse`：** 薯鸡只有一个全市场 SSE 新闻流，没有按股票检索的参数。本工具用一个进程内单例连接把最近约 1000 条快讯拉进本地缓冲（约 6–19 小时，取决于新闻量），再按 ticker、英文公司名与内置中文别名（英伟达、特斯拉、苹果、阿里等）过滤出与该 symbol 相关的条目；首次拉取约 5–7 秒，之后同一进程内按 `NEWS_CACHE_TTL_SECONDS` 复用。`meta.sources.shuji.note` 会写明缓冲覆盖的时间范围，避免把「缓冲小」误读成「没新闻」。

**模式 2（显式可选）`SHUJI_MODE=rag`：** 对每股按需 POST `https://la-1.kano520.com/api/v1/rag/search/`（Bearer `RADAR_API_KEY`，优先于旧 `SHUJI_API_KEY`；需开启 AI 的 Key；`query` 必填，发送 `query`、`hours`、`limit` 1–15）。

- 不自动回退到 SSE：RAG 失败时该源按错误/不可用返回；`{"results": []}` 是成功的空结果（`status=ok`、`count=0`），与报错区分。
- 单条结果复用现有新闻解析，校验必需字段及类型，允许服务端增加字段。仅有入库时间、发布时间为空的消息会跳过，以免旧闻影响当前情绪。缺少 `results` 或结构错误会明确报错。
- RAG 请求不读写单源或 merged 缓存，也不读写 `outputs/news_llm_cache.json`；混合源时非薯鸡条目单独缓存以保留既有复用。RAG 结果不做后台自动摘要（避免重复调用收费模型），手动「生成中文摘要」仍按请求执行且不写缓存。
- 该模式不依赖本地缓冲，也不会在本地保存消息。

**独立实时订阅 CLI（仅 `sse` 长连接，不保存消息）：**

```bash
tvdot shuji subscribe                 # 持续订阅；首次仅最新一条，断线自动重连并用 Last-Event-ID 续传
tvdot shuji subscribe --json          # 每条新闻一行 JSON
tvdot shuji subscribe --last-event-id 12345  # 从指定编号之后继续
```

订阅器忽略心跳，只有回调成功处理某条记录后才保存其编号并用于下次续传；`expired` 帧或 HTTP 401/403 会立即停止并提示检查密钥。它不读写进程内缓冲、不落盘、不改变旧拉流行为。

- 「快讯八合一」等聚合条目**本身没有原文链接**，会以无链接文本展示；其余源的条目仍然必须有 http(s) 链接才入库。
- 内容以中文为主，`lang=zh` 的条目在默认 `lexicon` 情绪引擎下**不计入**情绪指数；要计入需把 `NEWS_SENTIMENT_ENGINE` 切到 `llm` 并让摘要模型生成利好/中性/利空标签（面板会显示「未评分」提示）。
- SSE 模式下 401/403 会冷却 15 分钟且不发请求，换 Key 后立即解除；临时故障时优先展示 30 分钟内的旧缓冲。

### Reddit 社交舆情（可选）

1. 打开 <https://www.reddit.com/prefs/apps> 创建 **script** 类型应用；
2. 将 Client ID / Secret 填入 Web「设置 → 新闻与舆情」，或写入 `.env`：
   `REDDIT_CLIENT_ID`、`REDDIT_CLIENT_SECRET`、`REDDIT_USER_AGENT`、`REDDIT_SUBREDDITS`、`SOCIAL_MIN_SCORE`；
3. 未配置时 Reddit 功能自动隐藏并 `skipped`，不影响新闻、CLI 与 MCP。

社交层使用官方 OAuth application-only token（缓存到过期前 60 秒）与 90 次/60 秒限频，并对 NSFW、置顶帖、AutoModerator、低赞、推广词、多 cashtag 帖子降噪；短代码（如 `AI`）只接受 `$AI` 或公司短名匹配。

### 情绪指数（独立、仅供参考）

`tvdot/sentiment.py` 使用金融英文词典 + 否定处理 + 24 小时半衰期时间衰减，分别计算新闻与社交子指数（0–100，50 为中性，有效样本少于 3 条显示「样本不足」）。`NEWS_SENTIMENT_ENGINE=llm` 时优先使用摘要模型给出的利好/中性/利空标签，缺失时逐条回退词典。

> **情绪指数仅供参考，不计入技术综合评分，不构成投资建议。** 它不会影响 `compute_signal_summary` 的 `score`、选股排序、回测策略或预警规则；选股结果表也不包含情绪列。

### 中文摘要（多模型）

`tvdot/news_llm.py` 将未缓存新闻批量发送给摘要模型，要求只输出 JSON 数组，返回中文标题（≤40 字）、一句话摘要（≤60 字）与情绪标签。结果缓存于 `outputs/news_llm_cache.json`（原子写入、14 天过期、最多 3000 条）。模型提供商可独立于 Copilot 配置：

```bash
# .env 示例（留空 = 复用 LLM_PROVIDER / LLM_MODEL / LLM_API_KEY / LLM_BASE_URL）
NEWS_SOURCES=yahoo,finnhub,google,sec
NEWS_DEFAULT_DAYS=7
NEWS_DEFAULT_LIMIT=30
NEWS_CACHE_TTL_SECONDS=300
NEWS_GOOGLE_ZH=false
FINNHUB_API_KEY=
SEC_USER_AGENT=
SOCIAL_SOURCES=reddit
SOCIAL_MIN_SCORE=2
SOCIAL_CACHE_TTL_SECONDS=900
NEWS_SENTIMENT_ENGINE=lexicon
NEWS_LLM_SUMMARY=false
NEWS_LLM_PROVIDER=
NEWS_LLM_MODEL=
NEWS_LLM_API_KEY=
NEWS_LLM_BASE_URL=
NEWS_LLM_MAX_ITEMS=20
RADAR_API_KEY=
SHUJI_API_KEY=
SHUJI_MODE=sse
SHUJI_MAX_ITEMS=12
```

Web 端「新闻资讯」Tab 支持来源/标签过滤、公告子页、Reddit 指标条与热帖、手动「生成中文摘要」（LLM 未就绪时按钮禁用）；新闻每 5 分钟自动刷新（页面隐藏时跳过），不随 K 线周期切换重复请求。Copilot 问「为什么涨/跌、新闻、舆情、情绪、财报」等会拉取近 3 日新闻、公告与 Reddit 舆情，并在离线规则模式下也输出新闻表格与情绪指数。

更多关于 ChatGPT Dot 的配置说明请见 [`DOT_SETUP_PROMPT.md`](./DOT_SETUP_PROMPT.md) 与 [`SKILL.md`](./SKILL.md)。
