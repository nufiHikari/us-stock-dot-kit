# Moomoo OpenD (LV2) 美股 K 线数据源接入施工规范（QuantDesk Pro / `us-stock-dot-kit`）

> 本文档面向 **OpenCode Go (`opencode-go/deepseek-v4.1-flash`)** 编写，作为在 `/media/yz/Produc/skills/us-stock-dot-kit` 中实现「Moomoo OpenD LV2 美股 K 线数据源与实时推送」功能的唯一技术规范与分阶段施工图。

---

## 0. 关键保护与不可违背的约束

1. **严禁破坏未提交改动**：当前仓库存在未提交的 OpenD 托管与自选股优化改动（含 `tvdot/moomoo_opend.py`、`tests/test_moomoo_opend.py`、`tvdot/moomoo_sync.py`、`tvdot/web_server.py`、`tvdot/web_ui/*` 等）。**严禁**执行 `git checkout`、`git reset`、`git restore` 或覆盖已有 OpenD 管理与自选股逻辑。
2. **严禁在 `tvdot` 包顶层无条件 `import moomoo` 或 `import futu`**：必须统一复用 `tvdot/moomoo_sync.py` 中的 `load_quote_sdk()`、`detect_moomoo_sdks()`、`get_moomoo_settings()`、`check_opend_tcp()` 进行懒加载；未安装 SDK 或 OpenD 未启动时，现有 Web/CLI/MCP 与单测必须完全正常。
3. **测试隔离与现有单测兼容**：
   - 所有新增单元测试（`tests/test_moomoo_kline.py`）必须 **100% Mock** OpenD / SDK，**严禁**连接真实的 `127.0.0.1:11111` 或消耗用户的真实 30 天历史 K 线额度。
   - 必须保留原有 116 项单测全部通过。特别注意 `tests/test_local_agents.py` 第 703–705 行断言 `web_server._agent_price_context("NVDA", "30d", "15m")` 调用 `fetch_ohlcv("NVDA", period="30d", interval="15m")`，因此 `fetch_ohlcv()` 的默认 `usage="interactive"` 应作为默认关键字参数，且 `_agent_price_context` 保持原有调用签名不要额外传入 `usage=...`。
4. **复用现有代码模式**：
   - 复用 `tvdot/market_data.py` 中的 `_resample_ohlcv`、`PERIOD_TO_DAYS`、`INTRADAY_INTERVALS`、`FAST_INTRADAY_INTERVALS`、`_cache_get`/`_cache_set` 缓存体系。
   - 复用 `tvdot/web_server.py` 的 `_persist_env_updates()` 写 `.env`，复用 `escapeHtml()` 防范 XSS。

---

## 1. 场景分流与数据源路由矩阵（核心设计）

Moomoo OpenD LV2 适合低并发、高实时性单股看盘与盯盘；不适合批量扫描全市场/全自选股（会迅速耗尽 30 天滚动窗口的历史 K 线额度与触发 30 秒频控）。因此按调用场景 `usage` 强制分流：

### 1.1 调用场景定义（`usage` 参数）
- `usage="interactive"`（默认，适合 Moomoo LV2）：
  - Web 看盘主图（`GET /api/chart-data`）
  - 多周期共振简报（`GET /api/terminal-brief`）
  - AI Agent 上下文与少量标的对比（`_agent_price_context` / `api_agent_chat`）
  - 单股多周期分析（`tvdot/analyze.py`）
  - 单股回测（`tvdot/backtest.py`）
  - CLI 单股画图/指标（`tvdot/cli.py`：`chart`, `indicators`）
  - MCP 单股工具（`tvdot/mcp_server.py`：`us_stock_indicators`, `us_stock_generate_chart`, `us_stock_analyze`, `us_stock_backtest`）
- `usage="alert"`（适合 Moomoo LV2）：
  - 定时/手动预警评估（`tvdot/alerts.py` `_evaluate_rule()`），对最新价格实时性高度敏感。
- `usage="batch"`（**不适合 Moomoo，强制绕开**）：
  - 批量选股器扫描（`tvdot/screener.py` `_scan_one()` / `screen_us_stocks()`、`GET /api/screen`、`tvdot screen`、`us_stock_screen`、Copilot 自选股扫描）。
  - **强约束**：当 `usage == "batch"` 时，无论 `DATA_SOURCE` 是 `"auto"` 还是 `"moomoo"`，都**绝不调用 Moomoo OpenD**，直接按 `Alpaca`（若已配置 Key/Secret）→ `Yahoo Finance` 路由；且 `screen_us_stocks()` 在当前环境配置启用了 Moomoo（`source == "moomoo"` 或 `source == "auto" and moomoo_kline_enabled`）时，在返回字典 `note` 中附加清晰提示：
    > `批量选股已自动绕开 Moomoo OpenD，改用 Alpaca/Yahoo，以保护 30 天历史 K 线额度与频控。`
    （若已有 `tvscreener` 提示则拼接而非覆盖）。

### 1.2 非美股正股 / ETF 符号绕开规则
以下符号即使在 `usage="interactive"` / `"alert"` 下也跳过 Moomoo：
- 加密货币：`*-USD`（如 `BTC-USD`）
- 指数：`^*`（如 `^GSPC`, `^VIX`）
- 期货 / 外汇：含 `=`（如 `GC=F`, `EURUSD=X`）
- 显式非美股前缀：如 `HK.00700`、`SH.600519`
- OCC 期权代码：匹配 `^[A-Z]{1,6}\d{6}[CP]\d{8}$`

当跳过 Moomoo 时，自动走 `Alpaca`（若配置且非 crypto/非指数/非期货）或 `Yahoo Finance`，并在 `meta["fallback_reason"]` 中说明原因（例如 `"BTC-USD 不属于美股正股/ETF，已自动使用 Yahoo Finance"`）。

### 1.3 `DATA_SOURCE` 路由矩阵

| `DATA_SOURCE` / `source` 覆盖 | `usage in {"interactive", "alert"}`（美股正股/ETF） | `usage == "batch"` 或非美股特殊符号 |
| :--- | :--- | :--- |
| **`auto`**（默认） | 若 `MOOMOO_KLINE_ENABLED=true` 且本机已装 SDK 且 OpenD 端口可达 → 优先 Moomoo（失败自动回退 Alpaca → Yahoo，并在 `fallback_reason` 记录原因）；否则走 Alpaca → Yahoo | 绝不走 Moomoo；按 Alpaca（非 crypto）→ Yahoo |
| **`moomoo`** | 严格使用 Moomoo OpenD（OpenD 不可达/未装 SDK/无 K 线权限时**抛出清晰中文异常**，不静默降级）；非美股特殊符号仍回退 Yahoo | `batch` 强制走 Alpaca → Yahoo（绝不调用 Moomoo） |
| **`alpaca`** | 保持原行为：严格走 Alpaca | 保持原行为 |
| **`yfinance`** | 保持原行为：严格走 Yahoo Finance | 保持原行为 |

---

## 2. 现有代码库锚点（Codebase Anchors）

| 文件 | 关键符号 / DOM ID | 改造说明 |
| :--- | :--- | :--- |
| `tvdot/moomoo_sync.py` | `load_quote_sdk`, `detect_moomoo_sdks`, `get_moomoo_settings`, `check_opend_tcp` | 直接复用（只读引用，无需破坏原有自选股逻辑） |
| `tvdot/market_data.py` | `get_data_source_settings`, `fetch_ohlcv_with_meta`, `fetch_ohlcv`, `_resample_ohlcv`, `PERIOD_TO_DAYS`, `INTRADAY_INTERVALS`, `FAST_INTRADAY_INTERVALS` | 扩展环境变量读取、三源路由、分层 TTL 缓存、`usage` 参数与 `meta` 字段 |
| `tvdot/screener.py` | `_scan_one`, `screen_us_stocks` | `_scan_one` 显式传 `usage="batch"`；`screen_us_stocks` 增加额度保护 `note` |
| `tvdot/alerts.py` | `_evaluate_rule` | 显式传 `usage="alert"` |
| `tvdot/web_server.py` | `lifespan`, `_build_chart_payload`, `api_data_source_get`, `api_data_source_post`, `api_data_source_test` | `lifespan` 关闭管理器；新增 `/api/moomoo/kline/status` 与 `/api/chart-stream` SSE；扩展 `/api/data-source/*` |
| `tvdot/web_ui/index.html` | `#datasource-btn`, `#live-tick-pill`, `#datasource-config-form`, `#ds-source`, `#ds-test-btn` | 扩展数据源设置弹窗（Moomoo K 线设置、权限/双额度展示、测试按钮） |
| `tvdot/web_ui/app.js` | `state`, `els`, `refreshAll`, `loadDataSourceStatus`, `saveDataSourceConfig`, `runScreener` | 顶栏源状态徽标、SSE 实时 K 线更新 (`candleSeries.update`) 与连接清理、设置表单联动、修复测试反馈 |
| `tvdot/web_ui/styles.css` | `.live-tick-pill`, `.live-dot`, `.opend-*` | 补充实时流状态与数据源额度条轻量样式 |
| `tvdot/cli.py` | `build_parser`, `_cmd_chart`, `_cmd_indicators` | 为 `chart` 和 `indicators` 增加 `--source` 与 `--prepost` |
| `README.md` | 数据源说明章节 | 补充 Moomoo OpenD LV2 K 线源、实时推送与场景分流说明 |

---

## 3. 配置与环境变量契约（写入 `.env`）

共享 `MOOMOO_HOST`（默认 `127.0.0.1`）、`MOOMOO_PORT`（默认 `11111`）、`MOOMOO_SDK`（默认 `moomoo`），新增以下配置项：

- `DATA_SOURCE`：可选 `auto` | `moomoo` | `alpaca` | `yfinance`（默认 `auto`）
- `MOOMOO_KLINE_ENABLED`：`true` | `false`（默认 `true`，仅控制 `DATA_SOURCE=auto` 是否优先探测使用 Moomoo K 线）
- `MOOMOO_KLINE_AUTYPE`：`qfq` | `hfq` | `none`（默认 `qfq` 前复权）
- `MOOMOO_KLINE_SESSION`：`eth` | `all`（默认 `eth`；开启 `prepost=True` 时使用 `Session.ETH` 或全时段/含夜盘 `Session.ALL`）
- `MOOMOO_KLINE_MAX_SUBS`：整数 `5..200`（默认 `40`，本地订阅 LRU 软上限，为其他脚本留足额度）
- `MOOMOO_KLINE_STREAM`：`true` | `false`（默认 `true`，Web 主图是否启用 SSE 实时 K 线推送）

---

## 4. 核心模块详细设计：`tvdot/moomoo_kline.py`

### 4.1 已验证的 `moomoo-api` SDK 真实签名与避坑要点（务必严格遵守！）

1. **`get_cur_kline` 参数签名**：
   ```python
   ret, data = ctx.get_cur_kline(code, num, ktype=KLType.K_DAY, autype=AuType.QFQ)
   ```
   - **坑点**：`get_cur_kline` **不接受** `extended_time` 或 `session` 参数！扩展时段是在 `subscribe(...)` 时指定的：
   ```python
   ret, err = ctx.subscribe(
       [code],
       [subtype],
       is_first_push=True,
       subscribe_push=True,
       extended_time=bool(prepost),
       session=session_enum,
   )
   ```
   - `num` 最大 `1000`。
2. **`request_history_kline` 参数签名**：
   ```python
   ret, data, page_req_key = ctx.request_history_kline(
       code,
       start=start_str,
       end=end_str,
       ktype=ktype,
       autype=autype,
       max_count=1000,
       page_req_key=page_req_key,
       extended_time=bool(prepost),
       session=session_enum,
   )
   ```
   - 限频安全阈值：**55 次 / 31 秒**滑动窗口（低于 OpenD 官方 60 次 / 30 秒上限）。
   - 分页最大保护 `max_pages=10`。
3. **时间戳与时区陷阱（极关键）**：
   - `tvdot/market_data.py` 与 `tvdot/web_server.py` 的契约：所有周期 `DataFrame.index` 均为 **naive `DatetimeIndex`**，其中日内周期存储 **UTC 时间**（因为 `_format_chart_time` 在 `is_intraday=True` 时调用 `int(ts.timestamp())`，`pd.Timestamp` 朴素时间戳调用 `.timestamp()` 默认按 UTC 解释），日/周/月/季周期存储 `YYYY-MM-DD 00:00:00`。
   - Moomoo 美股返回的 `time_key` 字符串（例如 `"2026-12-09 09:30:00"`）默认是**美东时间 `America/New_York`**。
   - **标准化规则**：
     - 对日内周期（`K_1M`, `K_3M`, `K_5M`, `K_15M`, `K_30M`, `K_60M`, `K_120M`, `K_240M`）：
       1. `idx = pd.to_datetime(raw["time_key"])`
       2. 使用 `America/New_York` 本地化：优先 `idx.tz_localize("America/New_York", ambiguous="infer", nonexistent="shift_forward")`，若遇夏令时回拨单点歧义报错则回退 `ambiguous=True, nonexistent="shift_forward"`（或逐个/数组布尔处理）
       3. `.tz_convert("UTC").tz_localize(None)`。
     - 对日线及以上周期（`K_DAY`, `K_WEEK`, `K_MON`, `K_QUARTER`）：
       `pd.to_datetime(raw["time_key"]).dt.normalize()`（保持 `YYYY-MM-DD 00:00:00` naive 时间戳，不做 UTC 时区偏移）。
   - 列名规范：提取 `open/high/low/close/volume` → 重命名为 `["Open", "High", "Low", "Close", "Volume"]`，转 numeric，去 Open/High/Low/Close 缺失行，`Volume` 缺失填 `0`，按 index 升序排序并 `~df.index.duplicated(keep="last")`。
4. **OpenD 60 秒反订阅冷却**：
   - OpenD 规定订阅某个 `(code, subtype)` 后必须满 **60 秒**才允许 `unsubscribe`。
   - LRU 淘汰时，**只能**淘汰 `ref_count == 0` 且 `(now - subscribed_at) >= 62.0` 的最久未使用条目。若所有空闲条目都未满 62 秒，宁可临时允许超出软上限或记录 warning，也不要在 60 秒内强制调 `unsubscribe` 触发报错。
5. **切换 `prepost`（盘前盘后）的订阅兼容**：
   - 对同一 `(code, subtype)`，记录已订阅时的 `session_key`（如 `"RTH"` vs `"ETH"` vs `"ALL"`）。
   - 若请求切换了 `prepost`（例如从 `False` 切到 `True`），尝试用新 `session` 重新 `subscribe`（或在允许冷却时先 `unsubscribe` 再 `subscribe`）；若 OpenD 返回拒绝更改订阅时段的错误，捕获并平滑降级调用 `request_history_kline(..., extended_time=prepost, session=session_enum)` 保证当前请求拿到正确扩展时段数据！
   - 若配置为 `MOOMOO_KLINE_SESSION="all"` 且 `Session.ALL` 订阅或拉取返回无夜盘权限错误，自动降级一次使用 `Session.ETH` 重试。
6. **权限字段解析**：
   - 调用 `ctx.get_user_info(info_field=[sdk.UserInfoField.QOTRIGHT, sdk.UserInfoField.API])` 返回字典中：
     - `us_qot_right`：如 `"LV2"`、`"LV1"`、`"LV3"`、`"SF"`、`"BMP"`、`"NO"`、`"N/A"`。
     - `realtime_capable = str(us_qot_right).upper() in {"LV1", "LV2", "LV3", "SF"}`。
   - 调用 `ctx.query_subscription(is_all_conn=True)` 获取 `total_used`, `remain`（注意捕获异常避免阻断主流程）。
   - 调用 `ctx.get_history_kl_quota(get_detail=False)` 返回 `(ret, (used_quota, remain_quota, detail_list))`（同样做好容错与缓存）。

### 4.2 符号与周期映射规范

- `is_moomoo_kline_symbol(symbol: str) -> bool`：
  - 清洗去除 `NASDAQ:` / `NYSE:` 等冒号前缀，支持 `US.BRK.B` / `BRK-B`。
  - 拒绝：`*-USD`、`^*`、含 `=`、非 `US.` 前缀、OCC 期权。
- `to_moomoo_us_code(symbol: str) -> str`：
  - `NVDA` → `US.NVDA`
  - `BRK-B` → `US.BRK.B`
  - `US.BRK-B` → `US.BRK.B`
- 周期映射表 `INTERVAL_TO_MOOMOO`：
  - `1m`: `(KLType.K_1M, SubType.K_1M, None)`
  - `2m`: `(KLType.K_1M, SubType.K_1M, "2min")`
  - `3m`: `(KLType.K_3M, SubType.K_3M, None)`（若 OpenD 返回不支持 `K_3M`，自动回退 `(KLType.K_1M, SubType.K_1M, "3min")`）
  - `5m`: `(KLType.K_5M, SubType.K_5M, None)`
  - `15m`: `(KLType.K_15M, SubType.K_15M, None)`
  - `30m`: `(KLType.K_30M, SubType.K_30M, None)`
  - `60m` / `1h`: `(KLType.K_60M, SubType.K_60M, None)`
  - `90m`: `(KLType.K_30M, SubType.K_30M, "90min")`
  - `2h`: `(KLType.K_60M, SubType.K_60M, "2h")`（若选用 `K_120M` 会导致部分券商时段切分差异，统一基于 `K_60M` 重采样与 Alpaca/Yahoo 对齐更一致）
  - `4h`: `(KLType.K_60M, SubType.K_60M, "4h")`
  - `1d`: `(KLType.K_DAY, SubType.K_DAY, None)`
  - `1w` / `1wk`: `(KLType.K_WEEK, SubType.K_WEEK, None)`
  - `1mo`: `(KLType.K_MON, SubType.K_MON, None)`
  - `3mo`: `(KLType.K_QUARTER, SubType.K_QUARTER, None)`

### 4.3 `MoomooKlineManager` 关键职责

- **单例入口**：`get_moomoo_kline_manager()` + `close_moomoo_kline_manager()`。
- **快速可用性检查 (`is_available()`)**：
  - 检查 `detect_moomoo_sdks()`；
  - 若当前无连接：若距离上次 TCP 探测失败未满 `15.0s`（负缓存冷却），直接返回 `False`；否则用 `0.5s` 超时调用 `check_opend_tcp(host, port, timeout=0.5)`，失败则记下失败时间戳返回 `False`。
- **省历史额度两段式拉取 (`fetch_ohlcv(symbol, period, interval, prepost)`)**：
  1. 解析目标起止时间 `target_start_dt`（基于 `PERIOD_TO_DAYS` / `ytd` / `max` 推算 UTC 起点）。
  2. **Path A（零历史额度消耗）**：当 `realtime_capable` 为真时，先尝试订阅 `(code, base_subtype)`：
     - 若 `session_ok=True`，调用 `get_cur_kline(code, num=1000, ktype=base_ktype, autype=autype)`，标准化为 `cur_df`（记 `cur_fetched=True`），并将 `cur_df.tail(600)` 合并预热写入 `_live_bars[(code, base_interval)]`（为后续聚合周期实时推送提供完整桶数据），再与 `_live_bars` 合并。
     - 若 `session_ok=False`（冷却期无法切换时段），**不得**合并可能来自另一时段的 `_live_bars`，直接进入 Path B 拉取对应时段历史数据。
     - 判断是否足以覆盖需求（**注意：真实 OpenD 初始仅缓存约 60 根 `cur_kline`，绝不能以 `len(cur_df) < 950` 跳过历史回补**）：仅当 `cur_fetched` 且 `cur_df` 非空时才检查时间覆盖：
       - `req_days = max(1, (now_naive - cutoff).days)`
       - 若 `is_intraday and req_days <= 4`（例如 `1d`）：仅当 `(cur_df.index[-1] - cur_df.index[0]) >= timedelta(hours=6)` 且 `cur_df.index[0] <= cutoff + timedelta(days=4)` 时免拉历史（保证 60 根 `1m`=1h 或 60 根 `5m`=5h 自动补足完整交易日，而 60 根 `15m`=2+天直接 0 历史额度返回）。
       - 否则：`tol_days = 4 if not is_intraday else min(4, max(1, req_days // 3))`，仅当 `cur_df.index[0] <= cutoff + timedelta(days=tol_days)` 时免拉历史，`moomoo_method = "cur_kline"`。
  3. **Path B（历史回补 + 实时尾根合并）**：当未触发 Path A 免历史条件或无实时权限时，通过 5 分钟历史缓存 + **55 次/31 秒**限频调用 `request_history_kline` 拉取区间历史 `hist_df`（最多 `max_pages=10` 页），再按 `pd.concat([hist_df, cur_df])`（`session_ok=False` 时不混入非匹配时段的 `cur_df`）→ `sort_index()` → 去重 `keep="last"`（保证实时跳动中的当根 K 线优先覆盖历史快照），按需重采样后返回。`moomoo_method = "history+cur_kline"`（若无 `cur_df` 则 `"history_kline"`）。
  4. **单次重试**：若首次请求因连接断开报错，销毁旧连接重建后重试一次。
- **实时推送 Hub（`CurKlineHandlerBase` → `asyncio.Queue`）**：
  - 在连接 `OpenQuoteContext` 时注册 `CurKlineHandlerBase` 派生类回调处理器。
  - `on_recv_rsp` 收到 DataFrame 后提取 `(code, k_type, time_key, open, high, low, close, volume)`，标准化时间后更新内存 `_live_bars`，并将规范化事件投递到匹配的异步订阅监听器（`add_stream_listener(symbol, interval, prepost, loop, queue)` / `remove_stream_listener(...)`）。
  - 队列满时先 `get_nowait()` 丢弃最旧消息再 `put_nowait()`，绝不阻塞 SDK 回调线程。
  - 对于聚合周期（`2m`, `90m`, `2h`, `4h`），将收到的基础周期 bar 向下取整到目标周期桶起点（例如 `13:20` 对 `2h` 取整到 `12:00` 桶，合并当前周期桶的高低开收量）后再推送，或确保推送 `time` 与前端图表当前/最新一根对齐。
- **状态与测试函数**：
  - `get_moomoo_kline_status(refresh_quota: bool = False) -> dict[str, Any]`
  - `test_moomoo_kline(symbol: str = "SPY", interval: str = "15m") -> dict[str, Any]`（**优先使用 `get_cur_kline` 验证，0 消耗历史额度**）。

---

## 5. `tvdot/market_data.py` 与业务层改造规范

1. `get_data_source_settings()` 返回新增字段：
   - `"moomoo_kline_enabled"`: `_env_bool("MOOMOO_KLINE_ENABLED", True)`
   - `"moomoo_kline_autype"`: 校验 `{"qfq", "hfq", "none"}`，默认 `"qfq"`
   - `"moomoo_kline_session"`: 校验 `{"eth", "all"}`，默认 `"eth"`
   - `"moomoo_kline_max_subs"`: 整数范围 `5..200`，默认 `40`
   - `"moomoo_kline_stream"`: `_env_bool("MOOMOO_KLINE_STREAM", True)`
   - `"source"` 允许 `{"auto", "moomoo", "alpaca", "yfinance"}`，默认 `"auto"`。
2. `fetch_ohlcv_with_meta(symbol, period="6mo", interval="1d", prepost=False, source=None, usage="interactive") -> tuple[pd.DataFrame, dict[str, Any]]`：
   - 保持 `fetch_ohlcv(..., usage="interactive")` 向后兼容。
   - **缓存 Key**：纳入 `effective_source` 与 `usage`（防止 `batch` 与 `interactive` 互相污染，或按实际路由出的 `route_key` 区分）。
   - **TTL 分层**：
     - 实际使用 Moomoo 源：`FAST_INTRADAY_INTERVALS` `3s`，`INTRADAY_INTERVALS` `10s`，日线及以上 `30s`。
     - Alpaca / Yahoo：保持原 `15s` / `60s` / `300s`。
   - **返回值 `meta` 字段**：
     ```python
     {
         "source_used": "moomoo" | "alpaca" | "yfinance",
         "feed": "opend:LV2" | "iex" | "sip" | "yahoo",
         "realtime_capable": bool,
         "moomoo_method": "cur_kline" | "history+cur_kline" | "history_kline" | None,
         "requested_period": req_period,
         "effective_period": eff_period,
         "clamped": bool,
         "fallback_reason": str | None,
     }
     ```
3. **`tvdot/screener.py`**：
   - `_scan_one` 中调用 `fetch_ohlcv(symbol, period=period, interval=interval, usage="batch")`。
   - `screen_us_stocks()` 中，当 `get_data_source_settings()` 为 `source == "moomoo"` 或 `(source == "auto" and moomoo_kline_enabled)` 时，在返回 `note` 中补充“批量选股已自动绕开 Moomoo OpenD，改用 Alpaca/Yahoo，以保护 30 天历史 K 线额度与频控。”。
4. **`tvdot/alerts.py`**：
   - `_evaluate_rule()` 调用 `fetch_ohlcv(sym, period=period, interval=interval, usage="alert")`。

---

## 6. `tvdot/web_server.py` 接口与生命周期规范

1. **`lifespan` 清理**：
   - 在 `finally:` 块中调用 `close_moomoo_kline_manager()`，确保服务退出时调用 `OpenQuoteContext.close()`。
2. **`_build_chart_payload()`**：
   - 将 `meta.get("realtime_capable", False)` 与 `meta.get("moomoo_method")` 透传写入返回 JSON。
3. **`GET /api/data-source/config` 与 `POST /api/data-source/config`**：
   - `GET` 保留原有 `source`, `alpaca_configured`, `alpaca_feed`, `alpaca_key_preview`，并新增：
     - `moomoo_kline_enabled`, `moomoo_kline_autype`, `moomoo_kline_session`, `moomoo_kline_max_subs`, `moomoo_kline_stream`, `moomoo_sdk_installed`
   - `POST` 的 `DataSourceConfigUpdate` 扩展可选字段（全部给默认值保持向后兼容）：
     - `moomoo_kline_enabled: bool | None = None`
     - `moomoo_kline_autype: str | None = None`
     - `moomoo_kline_session: str | None = None`
     - `moomoo_kline_max_subs: int | None = None`
     - `moomoo_kline_stream: bool | None = None`
     - 若传入以上字段则校验后持久化到 `.env`（`MOOMOO_KLINE_*`），清空 OHLCV 缓存，并调用管理器刷新配置方法（如 `reset_settings()`）。
4. **`POST /api/data-source/test`**：
   - `DataSourceTestRequest` 新增 `provider: str = "alpaca"`（支持 `"alpaca"` | `"moomoo"`）。
   - `provider == "moomoo"` 时调用 `await asyncio.to_thread(test_moomoo_kline)` 返回检测结果。
   - `provider == "alpaca"` 时保持现有逻辑并在成功响应补充 `message`（如 `"SPY 15m 拿到 {len(df)} 根 K 线 ({feed.upper()})"`）便于前端展示。
5. **`GET /api/moomoo/kline/status`**：
   - 调用 `await asyncio.to_thread(get_moomoo_kline_status, refresh_quota=refresh)` 返回：
     `{available, connected, sdk_installed, host, port, us_qot_right, realtime_capable, active_subs, max_subs, sub_used, sub_remain, history_used, history_remain, error}`。
6. **`GET /api/chart-stream`（SSE 实时推送）**：
   - 查询参数：`symbol: str = Query("NVDA")`, `interval: str = Query("1d")`, `prepost: bool = Query(False)`, `source: str | None = Query(None)`。
   - 使用 `_AgentStreamingResponse`（内含 `aclosing`）返回 `media_type="text/event-stream"`，确保客户端断开后 `finally:` 立即注销监听器释放 `ref_count`。
   - 推送前判断是否允许实时流（`source` 非 `alpaca`/`yfinance`、配置开启 `moomoo_kline_stream`、符号属于美股正股/ETF、Moomoo 管理器可用且具备实时权限）：
     - 若不满足，发一条 `event: status` `{"connected": false, "mode": "polling", "reason": "..."}` 后正常结束流。
     - 若满足，注册监听并确保订阅，先发 `event: status` `{"connected": true, "mode": "stream", "source": "moomoo", "qot_right": "..."}`；之后收到推送（做 `250ms` 节流合并，避免高频成交刷爆浏览器）发 `event: kline` `{"symbol", "interval", "time", "open", "high", "low", "close", "volume", "updated_at_utc"}`；每 20 秒发 `event: heartbeat` `{"ts": ...}`。

---

## 7. Web UI 改造规范（`tvdot/web_ui/`）

1. **顶栏数据源按钮 (`#datasource-btn`) & `LIVE TICK`**：
   - 在 `refreshAll()` 拿到 `/api/chart-data` 后，按真实返回的 `chartData.source_used` / `chartData.feed` 更新 `#datasource-btn` 文本：
     - `moomoo` → 如 `Moomoo(LV2)`（依据 `feed` 解析权限）
     - `alpaca` → 如 `Alpaca(IEX)` / `Alpaca(SIP)`
     - `yfinance` → `Yahoo`
     - 若存在 `fallback_reason`，更新 `#datasource-btn.title` 提示用户为什么发生了自动回退。
   - 在 `loadDataSourceStatus()` 中在主图未加载或切换配置时作为初始兜底标签。
2. **SSE 主图实时流管理（`tvdot/web_ui/app.js`）**：
   - 在 `state` 增加 `klineEventSource: null`、`klineStreamConnected: false`、`lastBarTime: null`、`streamResyncTimer: null`、`userHoveringChart: false`。
   - 封装 `closeKlineStream()`：立即关闭 `state.klineEventSource` 并清理重算定时器。在切标的、切周期、切换 `RTH+ETH`、保存数据源设置以及 `window.addEventListener("beforeunload", closeKlineStream)` 时调用，**严防触发浏览器 HTTP/1.1 同源 6 连接上限**。
   - 当 `/api/chart-data` 返回 `chartData.source_used === "moomoo" && chartData.realtime_capable && state.dataSourceConfig?.moomoo_kline_stream !== false` 时调用 `connectKlineStream(...)`。
   - 收到 `event: kline` 时：
     - 用 `state.candleSeries.update({ time, open, high, low, close })` 更新主图最后一根 K 线；
     - 若 `VOL` 副图存在对应 series，用 `vol.update({ time, value: volume, color })` 同步更新成交量柱；
     - 同步更新 `state.chartPayload.candles` 末根/新增 bar，更新 `#live-tick-price`（及 `#live-tick-pill` 呼吸灯激活态 `.streaming`），且在用户未悬停十字线时刷新 `#hud-ohlcv` 最新价。
     - 若推送的 `time !== state.lastBarTime`（跨入新 K 线周期），设一个 `1500ms` 防抖定时器后台请求 `/api/chart-data` 同步指标线（EMA/MACD/TD 等），避免破坏用户操作。
3. **设置弹窗「行情数据源」Tab (`#datasource-config-form`)**：
   - 更新 `.ds-note` 说明：「看盘与预警优先使用 Moomoo OpenD LV2（实时推送，不扣历史额度）；批量选股自动绕开 Moomoo 改用 Alpaca/Yahoo 保护额度」。
   - `#ds-source` 增加 `<option value="moomoo">仅使用 Moomoo OpenD (美股正股/ETF)</option>`，并将 `auto` 文案更新为「自动（看盘/预警优先 Moomoo OpenD → Alpaca → Yahoo；选股自动绕开 Moomoo）」。
   - 增加 Moomoo K 线配置字段组：
     - `#ds-moomoo-enabled`（自动优先启用 Moomoo OpenD K 线）
     - `#ds-moomoo-stream`（启用实时 K 线 SSE 推送）
     - `#ds-moomoo-autype`（`qfq` / `hfq` / `none`）
     - `#ds-moomoo-session`（`eth` / `all`）
     - `#ds-moomoo-max-subs`（数字输入 `5..200`）
     - 状态展示栏 `#ds-moomoo-status-box`（展示 `us_qot_right`、订阅额度、30 天历史 K 线额度）
     - 按钮：`#ds-moomoo-test-btn`（测试 Moomoo K 线，调用 `POST /api/data-source/test` `provider="moomoo"`）与 `#ds-open-opend-btn`（一键跳转到第 3 个 Tab「Moomoo OpenD」）。
   - 修复原 `#ds-test-btn` 逻辑：检查 `res.ok && out.ok`，失败时用 `out.error || out.detail` 标红提示，成功时展示 `out.message || ...`。
   - 所有动态文本严格使用 `escapeHtml()`。
4. **选股器 (`runScreener`)**：
   - 若接口返回 `data.note`，在 `#scr-status` 中附加展示该说明。

---

## 8. CLI 与文档规范（`tvdot/cli.py`, `README.md`）

1. **`tvdot/cli.py`**：
   - `tvdot chart` 与 `tvdot indicators` 新增可选参数：
     - `--source` (`choices=["auto", "moomoo", "alpaca", "yfinance"]`, `default=None`)
     - `--prepost` (`action="store_true"`, `default=False`)
   - 透传给 `fetch_ohlcv(sym, period=args.period, interval=args.interval, prepost=args.prepost, source=args.source)`。
2. **`README.md`**：
   - 更新数据源说明，介绍 Moomoo OpenD LV2 K 线接入、SSE 实时推送以及选股自动分流保护机制。

---

## 9. 分阶段实施里程碑（M1–M5）

请严格按 **M1 → M5** 顺序逐步推进，每阶段完成后先补齐对应单测并运行全量测试确认全部通过，再进入下一阶段：

| 阶段 | 改动文件 | 核心交付与验收重点 | 阶段验证命令 |
| :--- | :--- | :--- | :--- |
| **M1：Moomoo K 线引擎** | 新增 `tvdot/moomoo_kline.py`、新建 `tests/test_moomoo_kline.py` | 懒加载 SDK、美股代码转换、美东→UTC 时区转换（含夏/冬令时）、周期映射与 `2m/90m/2h/4h` 重采样、`get_cur_kline` 优先省历史额度、`request_history_kline` 回补+55/31s限频+合并去重、62s LRU 退订保护、推送 Hub、状态/测试接口 | `.venv/bin/python -m unittest tests.test_moomoo_kline -v` |
| **M2：路由分流与额度保护** | 更新 `tvdot/market_data.py`, `tvdot/screener.py`, `tvdot/alerts.py`、扩充 `tests/test_moomoo_kline.py` | `DATA_SOURCE` 四态路由、`usage="interactive"|"alert"|"batch"`、`screener` 强制绕开 Moomoo 并输出 `note`、非美股特殊符号自动绕开、分层 TTL 缓存 | `.venv/bin/python -m unittest discover -s tests -v` |
| **M3：Web API & SSE 流** | 更新 `tvdot/web_server.py`、扩充 `tests/test_moomoo_kline.py` | `lifespan` 关闭清理、`/api/chart-data` 扩展字段、`/api/data-source/*` 扩展、`GET /api/moomoo/kline/status`、`GET /api/chart-stream` SSE 实时推送与断连注销 | `.venv/bin/python -m unittest discover -s tests -v` |
| **M4：Web 看盘工作台** | 更新 `tvdot/web_ui/index.html`, `tvdot/web_ui/app.js`, `tvdot/web_ui/styles.css` | 顶栏真实数据源徽标、`EventSource` 主图增量更新 + `LIVE TICK` 状态、防连接泄漏、数据源设置面板 Moomoo K 线配置与双额度状态、修复测试按钮提示、选股分流 `note` | `node --check tvdot/web_ui/app.js` & `.venv/bin/python -m unittest discover -s tests -v` |
| **M5：CLI、文档与总验收** | 更新 `tvdot/cli.py`, `README.md`、完善 `tests/test_moomoo_kline.py` | `tvdot chart/indicators --source --prepost`、README 更新、全量单测 + CLI 冒烟 + 静态约束自检 | 见下方最终验收清单 |

### 最终验收命令清单
```bash
# 1. 全量单元测试（不得破坏原有 tests/test_local_agents.py 等 116 项测试）
.venv/bin/python -m unittest discover -s tests -v

# 2. 前端 JS 语法检查
node --check tvdot/web_ui/app.js

# 3. CLI 冒烟检查
.venv/bin/python -m tvdot.cli chart --help
.venv/bin/python -m tvdot.cli indicators --help

# 4. 确认无顶层无条件 import moomoo/futu
grep -rn "^import moomoo\|^from moomoo\|^import futu\|^from futu" tvdot/ || echo "OK: lazy import only"
```
