# Moomoo 自选股同步功能实施规划（QuantDesk Pro / `us-stock-dot-kit`）

> 本文档面向 **OpenCode Go (DeepSeek V4.1 Flash)** 编写，作为在 `/media/yz/Produc/skills/us-stock-dot-kit` 中实现「Moomoo 自选股同步」功能的唯一技术规范与分阶段施工图。

---

## 1. 背景与总体架构

### 1.1 用户环境与现状基线
- **目标券商**：**Moomoo**（非富途牛牛），使用 `moomoo-api` SDK 连接本地或局域网运行的 **Moomoo OpenD** 网关（默认 TCP `127.0.0.1:11111`）。
- **可选回退**：配置支持 `MOOMOO_SDK`（`moomoo | auto | futu`，默认 `moomoo`），若选择 `auto` 可在未装 `moomoo` 时回退探测 `futu`，但默认与 UI/文案以 Moomoo 为主。
- **本机基线**：`.venv` 为 Python 3.12.3，当前尚未安装 `moomoo-api` 且 `11111` 端口未启动 OpenD。因此系统必须满足：
  1. `moomoo-api` 为**可选依赖且懒加载**，未安装时 Web 服务、CLI、MCP 与现有单测必须正常运行。
  2. **本地缓存优先 + 无 OpenD 降级**：同步结果持久化到 `outputs/watchlists.json`；日常看盘、选股、AI 对话全部读取本地缓存，并提供「手动粘贴代码 / CSV 导入」通道。
  3. **一期仅做单向只读拉取（Pull）**：仅从 Moomoo OpenD 读取分组与标的，不向 Moomoo 写回增删，避免误操作原账户自选列表。

### 1.2 总体数据流

```text
Moomoo App (云端自选股分组)
        ▲
        │ 加密长连接
Moomoo OpenD（127.0.0.1:11111）
        ▲
        │ TCP (moomoo-api · OpenQuoteContext)
        │ get_user_security_group / get_user_security
tvdot/moomoo_sync.py  ──(代码清洗 + 市场/品种过滤)──▶  tvdot/watchlist.py (outputs/watchlists.json 原子落盘)
                                                             ▲          │
                 手动粘贴 / CSV 导入 ─────────────────────────┘          │
                                                                        ▼
        ┌───────────────────┬───────────────────────┬───────────────────┬─────────────────┐
        ▼                   ▼                       ▼                   ▼                 ▼
  Web 顶栏快切下拉      底部 Dock「自选股」    选股器 universe=watchlist   AI Copilot 意图   CLI / MCP 工具
```

---

## 2. 现有代码库锚点（Codebase Anchors）

实现时请严格复用并衔接以下现有模块、函数与 DOM ID：

| 现有文件 | 关键符号 / DOM ID | 接入点说明 |
| :--- | :--- | :--- |
| `pyproject.toml` | `[project.optional-dependencies]` | 新增 `moomoo = ["moomoo-api>=8.0.0"]`（可选附带 `futu = ["futu-api>=8.0.0"]`） |
| `tvdot/chat_store.py` | `_STORE_LOCK`, `_load_unlocked`, `_save_unlocked` | 参照其 `threading.Lock` + `NamedTemporaryFile` + `os.fsync` + `replace` 原子 JSON 落盘模式实现 `tvdot/watchlist.py` |
| `tvdot/market_data.py` | `UNIVERSES`, `resolve_symbols`, `get_data_source_settings` | `resolve_symbols()` 扩展支持 `watchlist` 与 `watchlist:<group_name>`；参照 `get_data_source_settings()` 在新模块提供配置读取 |
| `tvdot/screener.py` | `STRATEGIES`, `screen_us_stocks` | `screen_us_stocks()` 已调用 `resolve_symbols()`，需同步兼容 `universe="watchlist"` 的空自选股提示与展示 |
| `tvdot/web_server.py` | `ENV_PATH`, `OUTPUTS_DIR`, `_persist_env_updates`, `api_screen`, `_detect_screen_intent`, `api_agent_chat`, `api_data_source_*` | 复用 `_persist_env_updates()` 持久化 `MOOMOO_*` 环境变量；放宽 `api_screen` 对 `watchlist` 校验；接入 `/api/moomoo/*`、`/api/watchlist*` 与 Copilot 自选股意图 |
| `tvdot/cli.py` | `build_parser`, `_cmd_screen`, `_cmd_alert` | 新增 `tvdot watchlist {groups,sync,list,import}` 子命令；放宽 `screen --universe` 校验支持 `watchlist` / `watchlist:<group>` |
| `tvdot/mcp_server.py` | `@mcp.tool()` | 新增 `us_stock_watchlist(action: str = "list", group: str = "") -> str` |
| `tvdot/web_ui/index.html` | `#quick-ticker-select`, `.dock-tabs`, `#scr-universe`, `#settings-modal`, `.modal-tabs`, `.prompt-chips` | 顶栏快捷下拉、底部 Dock 新增「自选股」Tab、选股池下拉、设置弹窗第 3 个 Tab「Moomoo OpenD」、Copilot 快捷提示词 |
| `tvdot/web_ui/app.js` | `state`, `els`, `escapeHtml`, `switchDockTab`, `runScreener`, `openModal`, `refreshAll` | 加载并渲染自选股列表/分组/同步/手动导入、设置弹窗表单提交与测试连接、选股池同步更新 |
| `tvdot/web_ui/styles.css` | 现有暗色终端样式变量与面板类 | 仅补充自选股工具栏、状态标签与表格的轻量样式，保持暗色终端风格一致 |

---

## 3. 配置与依赖契约

### 3.1 可选依赖（`pyproject.toml`）
在 `[project.optional-dependencies]` 中新增：
```toml
moomoo = [
    "moomoo-api>=8.0.0",
]
futu = [
    "futu-api>=8.0.0",
]
```
> 严禁在 `tvdot` 包顶层无条件 `import moomoo` 或 `import futu`。必须使用 `importlib` 在函数内部懒加载；未安装时返回清晰安装指引：`pip install "moomoo-api>=8.0.0"`（或 `uv pip install moomoo-api`）。

### 3.2 环境变量（写入 `.env`，复用 `_persist_env_updates()`）
- `MOOMOO_HOST`：默认 `127.0.0.1`
- `MOOMOO_PORT`：默认 `11111`（校验整数范围 `1..65535`）
- `MOOMOO_SDK`：默认 `moomoo`（可选值 `moomoo | auto | futu`）
- `MOOMOO_GROUPS`：默认空字符串 `""`（空表示拉取全部有效分组；非空为逗号分隔分组名）
- `MOOMOO_US_ONLY`：默认 `true`（仅保留美股 `US.*` 标的）
- `MOOMOO_EQUITIES_ONLY`：默认 `true`（仅保留正股 `STOCK` 与 `ETF`，过滤期权/指数等衍生品）

---

## 4. 本地缓存 Schema（`outputs/watchlists.json`）

默认路径：`Path(__file__).resolve().parent.parent / "outputs" / "watchlists.json"`（允许测试通过 `store_path` 参数注入临时路径）。

```json
{
  "version": 1,
  "active_group": "ALL",
  "last_sync": {
    "source": "moomoo",
    "host": "127.0.0.1",
    "port": 11111,
    "synced_at_utc": "2026-12-09T03:00:00Z",
    "added": ["PLTR"],
    "removed": ["INTC"],
    "skipped": {
      "non_us": 4,
      "non_equity": 2,
      "invalid": 0
    },
    "warnings": []
  },
  "groups": {
    "美股核心": {
      "group_type": "CUSTOM",
      "source": "moomoo",
      "items": [
        {
          "symbol": "NVDA",
          "raw_code": "US.NVDA",
          "name": "英伟达",
          "market": "US",
          "stock_type": "STOCK"
        },
        {
          "symbol": "BRK-B",
          "raw_code": "US.BRK.B",
          "name": "伯克希尔-B",
          "market": "US",
          "stock_type": "STOCK"
        }
      ]
    }
  }
}
```

### 聚合规则
- `active_group == "ALL"` 时，按 `groups` 的键顺序遍历所有分组的 `items`，按 `symbol` 去重保序返回。
- 指定具体分组（如 `"美股核心"`）时，仅返回该分组内的去重 `symbol` 列表；分组不存在则返回空列表 `[]`（或 `resolve_symbols` 明确报错，由调用方统一处理）。

---

## 5. 关键避坑与工程约束（Guardrails）

1. **2 秒 TCP 端口预检**：在实例化 `OpenQuoteContext(host=host, port=port)` 前，必须先执行 `socket.create_connection((host, port), timeout=2.0)` 并立即关闭探测 socket；连接失败直接抛出带中文指引的异常（提示先启动 Moomoo OpenD 并确认 Host/Port），避免 SDK 内部长阻塞或刷屏日志。
2. **连接必释放**：创建 `quote_ctx = sdk.OpenQuoteContext(host=host, port=port)` 后，所有查询必须包裹在 `try ... finally: quote_ctx.close()` 中，防止 OpenD 连接句柄泄漏。
3. **限频保护与单组容错**：
   - 先调用 `quote_ctx.get_user_security_group(group_type=sdk.UserSecurityGroupType.ALL)` 获取分组列表；若 `ret != sdk.RET_OK` 直接报错。
   - 遍历多个分组调用 `quote_ctx.get_user_security(group_name)` 时，相邻两次调用间必须 `time.sleep(0.25)` 防止触发 OpenD 频率限制（常见 30 次 / 30 秒上限）。
   - 某个系统分组（如部分只读系统分类）调用失败时，不得中断其余分组同步，应将 `"分组 <name> 拉取失败: <err>"` 追加进 `warnings` 列表。
4. **代码清洗与过滤规则**：
   - `US.NVDA` → `market="US"`, `symbol="NVDA"`
   - `US.BRK.B` → 去掉 `US.` 后将 `.` 转为 `-` → `symbol="BRK-B"`（匹配 `yfinance` 与 Alpaca）
   - 跳过指数代码（如 `US..SPX`、`US..DJI` 或 `stock_type == "IDX"`）与空代码，计入 `skipped.invalid` / `skipped.non_equity`
   - 当 `equities_only=True` 时：若存在 `stock_type` 字段，仅保留 `{"STOCK", "ETF"}`（不区分大小写）；同时用正则过滤 OCC 期权代码（如 `AAPL261218C00250000`），计入 `skipped.non_equity`
   - 当 `us_only=True` 时：跳过非 `US.` 前缀标的（如 `HK.00700`、`SH.600519`），计入 `skipped.non_us`
   - 手动导入（无 `US.` 前缀）：支持 `NVDA`, `US.NVDA`, `BRK.B`, `BRK-B`，统一转为 `BRK-B` 规范化形式，`raw_code` 记录原始输入（或 `US.<sym>`），`market="US"`, `stock_type="UNKNOWN"`
5. **非阻塞并发**：`tvdot/web_server.py` 中所有调用 `moomoo_sync` 或读写 `watchlists.json` 的接口，必须通过 `await asyncio.to_thread(...)` 执行，避免阻塞 FastAPI 事件循环。
6. **前端安全**：所有来自 OpenD 或手动输入的字符串（`symbol`, `name`, `group_name`, `error`, `warnings`）渲染到 DOM 前必须经 `app.js` 的 `escapeHtml()` 转义。

---

## 6. 模块与接口详细设计

### 6.1 `tvdot/watchlist.py`（核心存储与标准化）
建议公开函数：
- `normalize_moomoo_code(raw_code: str, *, market: str | None = None, stock_type: str | None = None, us_only: bool = True, equities_only: bool = True) -> tuple[str | None, str | None, str | None]`
  返回 `(normalized_symbol, market, skip_reason)`；`skip_reason` 取值为 `None | "non_us" | "non_equity" | "invalid"`。
- `parse_manual_symbols(text: str) -> list[dict[str, str]]`
  解析逗号、空格、换行、分号或简单 CSV（提取第一列或 `symbol`/`code` 列，跳过常见表头如 `symbol`/`code`/`ticker`），返回去重后的标准化 item 列表。
- `load_watchlist(store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]`
  读取完整结构；文件缺失或损坏时安全返回空结构。
- `get_watchlist_snapshot(store_path: Path = DEFAULT_WATCHLIST_PATH, group: str | None = None) -> dict[str, Any]`
  返回供 API/UI 使用的完整快照，包含 `all_symbols`、`group_names`、`active_symbols`、`counts` 等聚合字段。
- `get_watchlist_symbols(group: str | None = None, store_path: Path = DEFAULT_WATCHLIST_PATH) -> list[str]`
  供 `market_data.resolve_symbols()` 调用；`group` 为 `None` 或 `"ALL"` 时返回 `all_symbols`（或当 `group is None` 时按 `active_group` 或全部合并？**明确约定**：`watchlist` 固定返回全部自选股去重合集 `all_symbols`，`watchlist:<group_name>` 返回指定分组 `items`；若 `group_name` 存在则返回该组去重代码）。
- `save_synced_watchlist(groups_payload: dict[str, dict[str, Any]], *, sync_meta: dict[str, Any], replace: bool = True, store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]`
  原子写入同步结果，并与更新前的全量 `symbol` 集合对比计算 `added` 和 `removed` diff 写入 `last_sync`。
- `import_manual_watchlist(group_name: str, text: str, *, replace: bool = False, store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]`
  将手动导入写入指定分组（默认分组名 `"手动自选"`，支持替换或合并去重）。
- `set_active_group(group_name: str, store_path: Path = DEFAULT_WATCHLIST_PATH) -> dict[str, Any]`
  校验 `group_name == "ALL"` 或存在于 `groups` 中后更新 `active_group`。

### 6.2 `tvdot/moomoo_sync.py`（Moomoo OpenD 客户端）
建议公开函数：
- `detect_moomoo_sdks() -> dict[str, bool]`
  使用 `importlib.util.find_spec` 检测 `{"moomoo": bool, "futu": bool}`，不导入模块。
- `get_moomoo_settings() -> dict[str, Any]`
  读取 `MOOMOO_HOST`, `MOOMOO_PORT`, `MOOMOO_SDK`, `MOOMOO_GROUPS`, `MOOMOO_US_ONLY`, `MOOMOO_EQUITIES_ONLY`。
- `load_quote_sdk(sdk_pref: str = "moomoo") -> tuple[str, Any]`
  按 `moomoo` / `futu` / `auto`（先 `moomoo` 后 `futu`）懒加载 SDK 模块并返回 `(sdk_name, module)`；不可用时抛出可读中文 `RuntimeError`。
- `check_opend_tcp(host: str, port: int, timeout: float = 2.0) -> None`
  TCP 预检；不可达时抛出清晰 `ConnectionError`。
- `test_moomoo_connection(*, host: str | None = None, port: int | None = None, sdk: str | None = None) -> dict[str, Any]`
  执行 TCP 预检 → 打开 `OpenQuoteContext` → 调用 `get_user_security_group(UserSecurityGroupType.ALL)` → `close()`；返回 `{ok, sdk_used, host, port, groups: [{group_name, group_type}], latency_ms, error}`。
- `fetch_moomoo_watchlist(*, host: str | None = None, port: int | None = None, sdk: str | None = None, groups: list[str] | None = None, us_only: bool = True, equities_only: bool = True) -> dict[str, Any]`
  拉取目标分组（若 `groups` 为空，优先全部分组或过滤系统全市场空分组），逐组调用 `get_user_security(group_name)`（间隔 `0.25s`），对每条记录调用 `normalize_moomoo_code()` 清洗过滤，统计 `skipped` 与 `warnings`，返回标准结构供 `save_synced_watchlist()` 落盘。

### 6.3 `tvdot/market_data.py`、`tvdot/screener.py` 与 `tvdot/web_server.py`
1. **`tvdot/market_data.py`**：
   - `resolve_symbols(universe: str | None = None, symbols: str | None = None)`：
     当未传 `symbols` 且 `universe` 满足 `key == "watchlist"` 或 `key.startswith("watchlist:")`（注意保留大小写匹配的原始分组名）时，调用 `get_watchlist_symbols()`。
     - 若本地自选股为空，抛出友好 `ValueError("本地自选股列表为空，请先同步 Moomoo 自选股或手动导入代码。")`（或由 `api_screen` 返回 `400` / 提示信息，需在单测中明确约定）。
2. **`tvdot/web_server.py`**：
   - **选股接口 `GET /api/screen`**：允许 `universe == "watchlist"` 或 `universe.startswith("watchlist:")` 通过校验。
   - **Moomoo 配置与自选股 REST API**：
     - `GET /api/moomoo/config`：返回配置 + `sdk_installed: detect_moomoo_sdks()`。
     - `POST /api/moomoo/config`：校验 `port` (`1..65535`) 与 `sdk` (`moomoo|auto|futu`)，通过 `_persist_env_updates()` 写入 `.env`。
     - `POST /api/moomoo/test`：支持使用表单未保存参数测试 OpenD 连接与分组枚举。
     - `GET /api/watchlist`：返回 `get_watchlist_snapshot()`。
     - `POST /api/watchlist/sync`：请求体 `{groups?: list[str] | null, us_only?: bool | null, equities_only?: bool | null, replace?: bool}`；拉取并原子保存，返回 `{snapshot, sync}`。
     - `POST /api/watchlist/import`：请求体 `{group_name?: str, text: str, replace?: bool}`；解析并落盘。
     - `POST /api/watchlist/active-group`：请求体 `{group_name: str}`；切换当前活跃分组。
   - **AI Copilot 自选股意图集成**：
     - 在 `_detect_screen_intent(text)` 中识别关键词 `("自选", "自选股", "moomoo", "watchlist")`：
       - 一旦命中（哪怕用户只问“帮我看看我的 Moomoo 自选股表现”而不带“选股/扫描”字眼），返回 `(True, "watchlist", strategy)`（未指定策略时默认 `"all"` 按技术评分降序汇总）。
     - 在 `api_agent_chat()` 中：当 `universe == "watchlist"` 且本地已有自选股时，将其纳入扫描，并将结果 Markdown 注入 `tool_sections` 与 `deterministic_parts`；若本地自选股为空，追加一条 `step_sse` 提示并在 `tool_sections` 给出引导说明，绝不抛异常中断聊天流。

### 6.4 `tvdot/web_ui/`（前端看盘工作台）
1. **顶栏快切下拉 (`#quick-ticker-select`)**：
   - 保留原有常用美股选项（`NVDA`, `AAPL` 等），通过 JS 动态创建/更新 `<optgroup label="Moomoo 自选股">` 挂载本地缓存中的自选股列表（切换主图时若代码在下拉中则高亮选中）。
2. **底部 Dock 新增「自选股」Tab (`data-tab="watchlist"`)**：
   - 工具栏：分组下拉（`ALL` + 各 Moomoo 分组）、`↻ 同步 Moomoo` 按钮、`⚙ OpenD 设置` 快捷按钮、上次同步摘要（时间、来源、新增/移除 badge、跳过数与 warnings 提示）。
   - 主体区：自选股列表表格（代码、名称、分组、市场/类型；点击行一键切换主图 K 线），以及折叠/并排的「无 OpenD 手动导入区」（分组名输入 + 多行代码/CSV 文本框 + 覆盖/追加开关 + 导入按钮）。
3. **选股器下拉 (`#scr-universe`)**：
   - 新增「我的自选股 (全部 `watchlist`)」以及每个已同步分组对应的 `watchlist:<group_name>` 选项，同步或导入后自动刷新下拉选项。
4. **设置弹窗 (`#settings-modal`) 第 3 个 Tab「Moomoo OpenD」**：
   - 表单字段：SDK 选择（`moomoo (推荐) / auto / futu`）、OpenD Host、OpenD Port、指定分组（逗号分隔，留空同步全部）、`仅保留美股 (US.*)` 开关、`仅保留正股与 ETF` 开关。
   - 显示本机 `moomoo-api` 安装状态提示（已安装 / 未安装及安装命令）。
   - 操作按钮：`测试 OpenD 连接`（展示探测到的 Moomoo 分组名列表）、`保存配置`、`保存并立即同步`。
5. **Copilot 快捷提示词**：
   - 在 `.prompt-chips` 增加一条：`扫描我的 Moomoo 自选股技术评分与共振强弱`。

### 6.5 `tvdot/cli.py` 与 `tvdot/mcp_server.py`
- **CLI (`tvdot/cli.py`)**：
  - `tvdot watchlist groups [--host 127.0.0.1] [--port 11111] [--sdk moomoo] [--json]`
  - `tvdot watchlist sync [--host ...] [--port ...] [--sdk ...] [--group ...] [--all-markets] [--include-derivatives] [--append] [--json]`
  - `tvdot watchlist list [--group ...] [--json]`
  - `tvdot watchlist import --group "手动自选" --symbols "NVDA,US.BRK.B,SPY" [--replace] [--json]`
  - `tvdot screen --universe ...`：移除 `choices=list(UNIVERSES.keys())` 硬编码限制（改用自定义说明 + 运行时由 `resolve_symbols()` 校验），使 `--universe watchlist` 与 `--universe watchlist:美股核心` 正常可用。
- **MCP (`tvdot/mcp_server.py`)**：
  - 新增 `@mcp.tool() def us_stock_watchlist(action: str = "list", group: str = "") -> str`：支持 `list`（读取缓存返回 Markdown 表格）与 `sync`（连接 OpenD 同步后返回摘要）。

---

## 7. 分阶段实施里程碑（M1–M5）

请严格按 **M1 → M5** 顺序逐步推进，每阶段完成后运行对应验证命令，确认全绿再进入下一阶段：

| 阶段 | 改动范围 | 验收重点 | 验收命令 |
| :--- | :--- | :--- | :--- |
| **M1：存储与代码清洗** | 新增 `tvdot/watchlist.py` | 原子读写、diff (`added`/`removed`)、`US.BRK.B -> BRK-B`、跳过 `US..*` 与期权、CSV/文本解析 | `.venv/bin/python -m unittest tests.test_watchlist_moomoo -k Watchlist`（可在 M1 先建测试文件并逐步扩充） |
| **M2：Moomoo OpenD 适配器** | 新增 `tvdot/moomoo_sync.py`、更新 `pyproject.toml` | 懒加载可选 SDK、2s TCP 预检快速失败、`close()` 必执行、0.25s 限频、单组失败进 `warnings` | `.venv/bin/python -m unittest tests.test_watchlist_moomoo -k MoomooSync` |
| **M3：选股器、API 与 Copilot** | 更新 `tvdot/market_data.py`, `tvdot/screener.py`, `tvdot/web_server.py` | `resolve_symbols("watchlist")`、`TestClient` 测通 `/api/moomoo/*`、`/api/watchlist*`、`/api/screen?universe=watchlist` 与 Copilot 自选股意图 | `.venv/bin/python -m unittest discover -s tests -v` |
| **M4：Web UI 工作台** | 更新 `tvdot/web_ui/index.html`, `app.js`, `styles.css` | 顶栏自选快切、Dock「自选股」Tab、手动导入、选股下拉联动、设置弹窗第 3 Tab、XSS 转义 | `node --check tvdot/web_ui/app.js`（如本机有 `node`）+ 启动服务 `curl` 检查 `/` 与 `/api/watchlist` |
| **M5：CLI、MCP 与全量测试** | 更新 `tvdot/cli.py`, `tvdot/mcp_server.py`, `README.md`、完善 `tests/test_watchlist_moomoo.py` | `tvdot watchlist list/import/sync`、`tvdot screen --universe watchlist`、`us_stock_watchlist` 工具与全套 Mock 测试 | `.venv/bin/python -m unittest discover -s tests -v` & `.venv/bin/python -m tvdot.cli watchlist list` |

### 最终验收命令清单
```bash
# 1. 全量单元测试（不得破坏原有 tests/test_local_agents.py）
.venv/bin/python -m unittest discover -s tests -v

# 2. CLI 验证
.venv/bin/python -m tvdot.cli watchlist --help
.venv/bin/python -m tvdot.cli watchlist list

# 3. 前端 JS 语法检查（若系统已安装 node）
node --check tvdot/web_ui/app.js
```

---

## 8. 交给 OpenCode Go (DeepSeek V4.1 Flash) 的直接执行指令

复制下方内容发送给 OpenCode Go 即可开始施工：

```text
请先完整阅读仓库根目录的 MOOMOO_WATCHLIST_PLAN.md，严格按其中的约束、Schema 与 M1 -> M5 里程碑顺序在本项目中实现「Moomoo 自选股同步」功能。
每完成一个里程碑，先补齐对应单元测试并运行 `.venv/bin/python -m unittest discover -s tests -v` 确认通过后再推进下一阶段；全部完成后执行文档第 7 节的所有验收命令并汇报改动文件与测试输出。
```
