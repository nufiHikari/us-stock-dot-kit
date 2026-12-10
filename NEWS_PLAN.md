# 个股新闻资讯 / 社交舆情 / 情绪指数施工规范（QuantDesk Pro / `us-stock-dot-kit`）

> 本文档面向 **DeepSeek** 施工代理编写，是在 `/media/yz/Produc/skills/us-stock-dot-kit` 中实现「个股新闻聚合 + Reddit 社交舆情 + 独立情绪指数 + 多模型中文摘要」功能的唯一技术规范和分阶段施工图。请严格按 **M1 → M7** 顺序推进，每个阶段先补齐单测、跑通全量测试，再进入下一阶段。

---

## 0. 关键保护与不可违背的约束

1. **不要破坏已有改动和功能**：严禁执行 `git checkout`、`git reset`、`git restore`、`git stash` 或覆盖已有的 Moomoo OpenD、自选股、K 线、Copilot 逻辑。只做**增量修改**。
2. **情绪指数与技术评分严格隔离（最高优先级）**：
   - 严禁修改 `tvdot/indicators.py` 中 `compute_signal_summary()` 的 `score`（-100..+100）、多周期共振里的 `macro_score` / `mom_score` / `pa_score`、`tvdot/analyze.py` 的 `avg_score`、`tvdot/screener.py` 按 `score` 的排序、`tvdot/backtest.py` 的任何策略，以及 `tvdot/alerts.py` 现有的技术类条件。
   - `tvdot/indicators.py`、`tvdot/screener.py`、`tvdot/backtest.py`、`tvdot/analyze.py` **不得 import** `tvdot.news` / `tvdot.social` / `tvdot.sentiment` / `tvdot.news_llm`。
   - 情绪相关字段一律叫 `sentiment` / `sentiment_index`，**不得**使用 `score` 这个键名，避免和技术评分混淆。
   - 选股结果表不加情绪列。
3. **只走官方 / 授权渠道，不绕过任何访问控制**：
   - 只用本文第 2 节列出的接口。**严禁**爬取 X/Twitter 网页，严禁使用 twscrape、snscrape、Nitter、Playwright/Selenium 无头浏览器，也严禁伪造浏览器 UA、借用账号 Cookie。
   - 只要响应是 `401/403/429`，或者响应体是 HTML 验证页（含 `Just a moment`、`challenges.cloudflare.com`、`captcha`），就把该源标记为 `unavailable`，在 `meta.sources[provider].error` 中写明原因，**不重试、不换 UA、不换路径**。（已知 2026-12-10 实测 StockTwits 匿名接口返回 403 + Cloudflare 验证，因此本期**不实现** StockTwits 和 X 适配器，只预留接口。）
   - 只保存标题、源自带摘要、链接、元数据，**不抓取、不存储文章正文**。
4. **零新增强制依赖**：只用已有的 `httpx`、`yfinance`、`pandas` 和标准库（`xml.etree.ElementTree`、`email.utils`、`difflib`、`concurrent.futures`、`hashlib`、`re`）。不要新增 `feedparser`、`praw`、`openai` 等依赖。
5. **没有任何 Key 也必须能用**：没配 Key 时，Yahoo、Google News RSS、SEC（只要 `SEC_USER_AGENT` 为空时用默认 UA `us-stock-dot-kit/0.1 (contact: unset)`，并在 meta 中提示用户配置邮箱）依然可用；Alpaca、Finnhub、Reddit 没配 Key 时 `skipped`，不报错。
6. **测试隔离**：
   - 所有新增单测必须 **100% Mock** 网络（`unittest.mock.patch` 掉 `httpx.Client` / `yfinance.Ticker` / LLM 调用），**严禁**访问真实网络或调用真实大模型。
   - 当前基线：`.venv/bin/python -m unittest discover -s tests` → **Ran 188 tests, OK**。施工全程必须保持原有 188 项全部通过。
   - `tests/test_local_agents.py` 中对 `web_server._agent_price_context("NVDA", "30d", "15m")` 调用 `fetch_ohlcv(...)` 的断言不得被破坏，不要修改 `_agent_price_context` 的签名和行为。
7. **复用现有代码模式**：
   - 缓存：复用 `tvdot/market_data.py` 的 `_cache_get(key)` / `_cache_set(key, value, ttl_seconds)`（key 为 tuple，首元素用 `"news"` / `"social"` / `"sec_cik"` 区分）。
   - 写 `.env`：复用 `tvdot/web_server.py` 的 `_persist_env_updates()`；Key 回显复用 `_mask_key()`。
   - LLM 配置：复用 `_llm_settings()` / `_resolve_llm_settings()` / `_is_llm_ready()` 和现有的流式函数（见第 6 节）。
   - 前端：所有动态文本一律经过 `escapeHtml()`；外链一律 `target="_blank" rel="noopener noreferrer"`，且只允许 `http/https` 协议的 URL。
8. **时间统一**：内部一律使用 UTC ISO8601（`2026-12-10T07:22:35Z`）；前端展示时转为本地时间并显示相对时间（如「3 小时前」）。

---

## 1. 功能总览

```mermaid
flowchart LR
  subgraph News["tvdot/news.py"]
    Y[yahoo] --> AGG
    A[alpaca] --> AGG
    F[finnhub] --> AGG
    G[google_rss] --> AGG
    S[sec_edgar] --> AGG
    AGG["fetch_news()<br/>并发 + 合并 + 去重 + 打标签"]
  end
  subgraph Social["tvdot/social.py"]
    R[reddit] --> SAGG["fetch_social()<br/>过滤 + 降噪 + 聚合指标"]
    X["x / xai / stocktwits<br/>(仅预留接口)"] -.-> SAGG
  end
  AGG --> SEN["tvdot/sentiment.py<br/>词典打分 + sentiment_index"]
  SAGG --> SEN
  AGG --> LLM["tvdot/news_llm.py<br/>多模型中文摘要"]
  SEN --> OUT
  LLM --> OUT
  OUT["Web API / CLI / MCP / Copilot"]
```

本期范围（M1–M7）：5 个新闻源、Reddit 社交舆情、独立情绪指数、多模型中文摘要、Web / CLI / MCP / Copilot 四入口、Web UI。

**本期不做**（留到后续）：X API v2 / xAI / StockTwits 适配器的实际实现（只预留 provider 接口和配置项）、新闻和舆情预警规则、K 线新闻 marker、Alpaca News WebSocket 实时推送、大盘新闻。

---

## 2. 数据源契约（已核对的官方接口）

所有 HTTP 请求统一：`httpx.Client(timeout=10.0, follow_redirects=True)`，单个源失败只影响自己。

### 2.1 Yahoo Finance（`provider="yahoo"`，免费，零配置）
- 调用 `yfinance.Ticker(symbol).news`，返回约 10 条。
- **新版结构**（已实测）：每项 `{"id", "content": {...}}`，取 `content.title`、`content.summary`（或 `description`）、`content.pubDate`（ISO8601）、`content.provider.displayName`、`content.canonicalUrl.url`（无则 `content.clickThroughUrl.url`）、`content.thumbnail.originalUrl`、`content.contentType`（只保留 `STORY` / `VIDEO`）。
- **兼容旧版结构**：`title`、`link`、`publisher`、`providerPublishTime`（Unix 秒）、`relatedTickers`。两种都要解析，字段缺失时容错。

### 2.2 Alpaca News（`provider="alpaca"`，复用 `ALPACA_API_KEY` / `ALPACA_API_SECRET`）
- `GET https://data.alpaca.markets/v1beta1/news`
- Header：`APCA-API-KEY-ID`、`APCA-API-SECRET-KEY`（与 `market_data.py` 中 Alpaca bars 相同的 Key）。
- Query：`symbols=NVDA`、`start=<UTC ISO>`、`end=<UTC ISO>`、`limit=50`、`sort=desc`、`include_content=false`。
- 字段：`id`、`headline`、`summary`、`author`、`created_at`、`updated_at`、`url`、`symbols`（list）、`source`、`images`（取 `size=="small"` 或第一张）。
- Key 未配置 → `skipped`，原因 `"未配置 Alpaca Key"`。

### 2.3 Finnhub（`provider="finnhub"`，需 `FINNHUB_API_KEY`，免费档 60 次/分）
- `GET https://finnhub.io/api/v1/company-news?symbol=NVDA&from=YYYY-MM-DD&to=YYYY-MM-DD&token=<KEY>`
- 字段：`id`、`headline`、`summary`、`source`、`url`、`image`、`datetime`（Unix 秒）、`related`（逗号分隔字符串）、`category`。
- 内置限频：滑动窗口 55 次 / 60 秒（参考 `moomoo_kline.py` 的限频实现，可独立写一个小类 `_RateLimiter`）。

### 2.4 Google News RSS（`provider="google"`，免费）
- 英文：`GET https://news.google.com/rss/search?q=<query>&hl=en-US&gl=US&ceid=US:en`
- 中文（`NEWS_GOOGLE_ZH=true` 时额外请求一次）：`hl=zh-CN&gl=CN&ceid=CN:zh-Hans`
- `query` = `"{SYMBOL}" stock when:{days}d`；若能拿到公司短名（如 `NVIDIA`），则用 `("{SYMBOL}" OR "{短名}") stock when:{days}d`。`days` 上限 30。
- **公司短名**统一由 `news.py` 中的 `_company_short_name(symbol) -> str | None` 提供（Reddit 也复用）：取 `market_data.get_fundamentals(symbol)["name"]`（例如 `"NVIDIA Corporation"`），去掉 `Corporation / Corp / Inc / Incorporated / Ltd / Holdings / Group / plc / Co` 及标点等后缀，结果长度 < 3 或等于代码本身时返回 `None`；异常一律返回 `None`。单测中必须 patch 掉 `get_fundamentals`。
- 用 `xml.etree.ElementTree` 解析 `channel/item`：`title`（格式通常是 `"标题 - 来源"`，要拆出来源）、`link`、`pubDate`（RFC822，用 `email.utils.parsedate_to_datetime`）、`source` 元素文本、`guid`。
- 中文结果 `lang="zh"`，英文 `lang="en"`。
- 该源缓存 TTL 不得低于 600 秒，避免频繁请求。

### 2.5 SEC EDGAR（`provider="sec"`，免费，需 `SEC_USER_AGENT`）
- SEC 要求 UA 包含联系方式，形如 `us-stock-dot-kit/0.1 your@email.com`；限 10 次/秒。
- 代码 → CIK：`GET https://www.sec.gov/files/company_tickers.json`，结构 `{"0": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"}, ...}`；整表缓存 86400 秒（key `("sec_cik",)`）。
- 文件列表：`GET https://data.sec.gov/submissions/CIK{cik:010d}.json`，取 `filings.recent` 下的并列数组 `form`、`filingDate`、`acceptanceDateTime`、`accessionNumber`、`primaryDocument`、`primaryDocDescription`、`items`。
- 只保留 `days` 内、`form ∈ {8-K, 10-Q, 10-K, 6-K, 20-F, S-1, 4, SC 13D, SC 13G, 144, DEF 14A}` 的记录。
- 链接：`https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accessionNumber 去掉 "-"}/{primaryDocument}`。
- 8-K `items` 映射为中文标题后缀，至少包含：`1.01 重大协议`、`2.02 业绩发布`、`5.02 高管变动`、`7.01 Reg FD 披露`、`8.01 其他事项`、`2.05 重组/裁员`。
- `kind="filing"`（新闻为 `kind="news"`），`headline` 形如 `"8-K：2.02 业绩发布"`，`source="SEC EDGAR"`。
- 非美股代码（加密 `*-USD`、指数 `^*`、含 `=`、`HK.`/`SH.` 前缀）直接 `skipped`。

### 2.6 Reddit（`provider="reddit"`，社交舆情，需免费 OAuth 应用）
- 用户在 `https://www.reddit.com/prefs/apps` 创建 **script** 类型应用，拿到 `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`。如果 Reddit 要求申请审核，按官方流程办理；没配置时社交功能自动隐藏，不报错。
- 取 Token（application-only）：`POST https://www.reddit.com/api/v1/access_token`，Basic Auth（client_id:secret），表单 `grant_type=client_credentials`；Token 缓存到 `expires_in - 60` 秒。
- 搜索：`GET https://oauth.reddit.com/r/{sub1+sub2+...}/search`，Header `Authorization: bearer <token>`，Query `q=<query>&restrict_sr=1&sort=new&t=week&limit=100&raw_json=1`。
- UA **必须**按 Reddit 规范：`REDDIT_USER_AGENT`，默认 `linux:us-stock-dot-kit:0.1 (by /u/unknown)`。
- 限频：滑动窗口 90 次 / 60 秒（官方上限约 100 次/分）。
- 字段（`data.children[].data`）：`id`、`title`、`selftext`（截断到 500 字）、`author`、`subreddit`、`created_utc`、`score`、`num_comments`、`upvote_ratio`、`permalink`（拼成 `https://www.reddit.com{permalink}`）、`url`、`over_18`、`stickied`。
- `query` = `"{SYMBOL}" OR "${SYMBOL}"`，有公司短名时再加 `OR "{短名}"`。

### 2.7 预留：X API v2 / xAI / StockTwits
- `social.py` 中定义 `SocialProvider` 协议和注册表，`x`、`xai`、`stocktwits` 只注册占位实现：始终返回 `status="not_implemented"`、`items=[]`。
- 配置项 `X_BEARER_TOKEN`、`XAI_API_KEY`、`STOCKTWITS_ACCESS_TOKEN` 只读取、只在设置页展示「后续支持」，本期不发任何请求。

---

## 3. 配置与环境变量契约（写入 `.env`）

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `NEWS_SOURCES` | `yahoo,alpaca,finnhub,google,sec` | 启用的新闻源，逗号分隔 |
| `NEWS_DEFAULT_DAYS` | `7` | 默认回看天数，安全范围 `1..30` |
| `NEWS_DEFAULT_LIMIT` | `30` | 合并后最多返回条数，范围 `1..100` |
| `NEWS_CACHE_TTL_SECONDS` | `300` | 新闻缓存，范围 `60..3600`（Google 源至少 600） |
| `NEWS_GOOGLE_ZH` | `false` | 是否额外抓 Google News 中文结果 |
| `FINNHUB_API_KEY` | 空 | Finnhub Key |
| `SEC_USER_AGENT` | 空 | SEC 要求的 UA（含邮箱） |
| `SOCIAL_SOURCES` | `reddit` | 启用的社交源；`off` 关闭 |
| `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` | 空 | Reddit OAuth 凭证 |
| `REDDIT_USER_AGENT` | `linux:us-stock-dot-kit:0.1 (by /u/unknown)` | Reddit UA |
| `REDDIT_SUBREDDITS` | `wallstreetbets,stocks,investing,StockMarket,options` | 搜索的板块 |
| `SOCIAL_MIN_SCORE` | `2` | 帖子最低赞数（降噪） |
| `SOCIAL_CACHE_TTL_SECONDS` | `900` | 社交缓存，范围 `300..3600` |
| `X_BEARER_TOKEN` / `XAI_API_KEY` / `STOCKTWITS_ACCESS_TOKEN` | 空 | 预留，本期不使用 |
| `NEWS_SENTIMENT_ENGINE` | `lexicon` | `lexicon`（词典）或 `llm`（有 LLM 结果时用 LLM 标签，否则逐条回退词典） |
| `NEWS_LLM_SUMMARY` | `false` | 是否在拉新闻后**自动**生成中文摘要；关闭时只能在 UI / CLI 手动触发 |
| `NEWS_LLM_PROVIDER` | 空 | 摘要专用模型提供商；**留空 = 复用 `LLM_PROVIDER`** |
| `NEWS_LLM_MODEL` | 空 | 摘要专用模型；留空 = 复用 `LLM_MODEL`（provider 也留空时）或该 provider 的默认模型 |
| `NEWS_LLM_API_KEY` / `NEWS_LLM_BASE_URL` | 空 | 摘要专用 Key / 地址；留空 = 复用 `LLM_API_KEY` / `LLM_BASE_URL`（仅在 provider 相同时复用） |
| `NEWS_LLM_MAX_ITEMS` | `20` | 单次摘要最多条数 |

所有数值配置用一个 `_clamp_int(value, default, lo, hi)` 读取，非法值回退默认值。

---

## 4. 现有代码库锚点（Codebase Anchors）

| 文件 | 关键符号 / DOM ID | 改造说明 |
| :--- | :--- | :--- |
| `tvdot/market_data.py` | `_cache_get`, `_cache_set`, `get_data_source_settings`（读 Alpaca Key）, `get_fundamentals`（取公司短名） | **只读引用**，不修改 |
| `tvdot/web_server.py` | `lifespan`, `_persist_env_updates`, `_mask_key`, `_llm_settings`, `_resolve_llm_settings`, `_is_llm_ready`, `_format_model_badge`, `_stream_openai_compat`, `_stream_anthropic_compat`, `DEFAULT_MODELS`, `api_agent_chat`, `_extract_tickers`, `_detect_screen_intent` / `_detect_backtest_intent` / `_detect_alert_intent` / `_detect_opend_intent`, `step_sse` / `delta_sse`（在 `api_agent_chat` 内）, `tool_sections`, `deterministic_parts`, `OUTPUTS_DIR` | 新增新闻、社交、情绪、摘要、配置路由；新增 `_llm_complete_text()`；`api_agent_chat` 中新增新闻意图分支和情绪上下文 |
| `tvdot/local_agents.py` | `LOCAL_AGENT_PROVIDERS`, `build_agent_prompt`, `stream_codex`, `stream_antigravity` | **只读引用**，用于本地 CLI 模型的摘要调用 |
| `tvdot/cli.py` | `build_parser`, `_cmd_*` 风格 | 新增 `news`、`social`、`sentiment` 子命令 |
| `tvdot/mcp_server.py` | `mcp = FastMCP(...)`, `@mcp.tool()` 风格 | 新增 `us_stock_news`、`us_stock_social`、`us_stock_sentiment` |
| `tvdot/web_ui/index.html` | `.dock-tabs` / `.dock-tab[data-tab]` / `#tab-*.dock-panel`（第 129–295 行）, `#sb-brief` HUD（第 306 行起）, 设置弹窗 `.modal-tab-btn[data-modal-tab]` 与 `#llm-config-form` / `#datasource-config-form` / `#moomoo-config-form` | 新增「新闻资讯」Dock Tab、HUD 情绪卡与要闻卡、设置弹窗「新闻与舆情」Tab |
| `tvdot/web_ui/app.js` | `escapeHtml`（第 244 行）, `refreshAll`（第 994 行）, `renderTerminalBrief`（第 916 行）, Dock 切换（第 319、2885 行）, 弹窗 Tab 切换（第 3095、3121 行） | 新增 `loadNews` / `loadSocial` / `loadSentiment` / `renderNewsPanel` / `saveNewsConfig` 等 |
| `tvdot/web_ui/styles.css` | `.dock-*`, `.brief-*`, `.bias-pill` | 新增 `.news-*`、`.sent-*` 样式 |
| `README.md`, `.gitignore` | — | 补充文档；确认 `outputs/` 已被忽略（`news_llm_cache.json` 写在 `outputs/` 下） |

---

## 5. 核心模块详细设计

### 5.1 统一数据模型（`tvdot/news.py` 顶部，用 `TypedDict` 或普通 dict + 构造函数）

```python
NewsItem = {
  "id": str,               # f"{provider}:{源ID}"；无源 ID 时用 sha1(规范化URL)[:16]
  "kind": "news" | "filing",
  "symbol": str,           # 主代码（大写）
  "related": list[str],    # 同时提及的其他代码，去重排序
  "headline": str,
  "summary": str,          # 源自带摘要，去 HTML 标签，截断 600 字
  "url": str,              # 只允许 http/https
  "source": str,           # 媒体名，如 Reuters / Benzinga / SEC EDGAR
  "provider": str,         # yahoo | alpaca | finnhub | google | sec
  "providers": list[str],  # 去重合并后，所有命中过的 provider
  "published_at": str,     # UTC ISO8601
  "image": str | None,
  "lang": "en" | "zh",
  "tags": list[str],       # 见 5.3
  "sentiment": float | None,      # -1..+1，词典结果
  "sentiment_label": str | None,  # "利好" | "中性" | "利空"
  "zh_headline": str | None,      # LLM 中文标题（未生成为 None）
  "zh_summary": str | None,       # LLM 一句话中文摘要
  "llm_label": str | None,        # LLM 判断的 "利好" | "中性" | "利空"
}

SocialPost = {
  "id": str, "provider": "reddit", "symbol": str,
  "title": str, "text": str, "url": str,
  "author": str, "community": str,   # Reddit 板块名
  "created_at": str,                 # UTC ISO8601
  "likes": int, "comments": int, "reposts": int | None, "upvote_ratio": float | None,
  "followers": int | None,           # 预留给 X
  "cashtags": list[str],
  "sentiment": float | None, "sentiment_label": str | None,
}
```

### 5.2 `tvdot/news.py` 公共接口

```python
def get_news_settings() -> dict[str, Any]
def fetch_news(
    symbol: str,
    days: int | None = None,
    limit: int | None = None,
    sources: list[str] | None = None,
    *,
    refresh: bool = False,
    with_sentiment: bool = True,
) -> dict[str, Any]
# 返回：
# {
#   "symbol": "NVDA",
#   "items": [NewsItem, ...],            # 按 published_at 倒序
#   "meta": {
#     "fetched_at": iso, "cached": bool, "days": 7, "limit": 30,
#     "sources": {"yahoo": {"status": "ok|skipped|error|unavailable", "count": 10, "error": "", "elapsed_ms": 320}, ...}
#   }
# }
def test_news_provider(provider: str, symbol: str = "AAPL") -> dict[str, Any]   # {"ok": bool, "message": str, "count": int}
```

实现要求：
- 符号规范化：去空格转大写；`US.NVDA` → `NVDA`；`BRK.B` 保留（Yahoo 用 `BRK-B`，Alpaca/Finnhub 用 `BRK.B`，各适配器内部转换）。
- 每个适配器签名统一：`_fetch_<provider>(symbol: str, start: datetime, end: datetime, settings: dict) -> list[NewsItem]`；注册到 `NEWS_PROVIDERS: dict[str, Callable]`。
- 用 `ThreadPoolExecutor(max_workers=5)` 并发调用，单源超时 12 秒。每个源结果单独缓存（key `("news", provider, symbol, days)`），合并后的结果再缓存一份（key `("news", "merged", symbol, days, tuple(sorted(sources)))`）。`refresh=True` 时跳过缓存读取。
- 第 0 节第 3 条的「验证页 / 403 / 429 识别」统一写成 `_check_blocked(resp) -> str | None`，所有适配器都要调用。
- **去重**（`_dedupe(items)`）：
  1. URL 规范化：去掉 scheme、`www.`、query 中 `utm_*` / `guccounter` 等跟踪参数、末尾 `/`；规范化 URL 相同即重复。
  2. 标题规范化：小写、去掉末尾 `" - 来源"`、去标点、合并空白；`difflib.SequenceMatcher(None, a, b).ratio() >= 0.90` 即重复。比较只在发布时间相差 48 小时内的条目间进行（避免 O(n²) 过大：先按时间排序，窗口内比较）。
  3. 合并时保留优先级最高的 provider 的主记录：`alpaca > finnhub > yahoo > google`（`sec` 不与新闻去重）；`providers` 合并，`related` 取并集，`summary` / `image` 取非空者。
- 过滤：`published_at` 在 `[now - days, now + 5min]` 之外的丢弃；无 `headline` 或无合法 URL 的丢弃。

### 5.3 标签规则（`_tag_item(item) -> list[str]`，正则、大小写不敏感，基于 headline + summary）

| tag | 关键词示例 |
| :--- | :--- |
| `earnings` | earnings, EPS, revenue, quarterly results, beats, misses, 财报, 业绩 |
| `guidance` | guidance, outlook, forecast, raises/cuts guidance, 指引 |
| `analyst` | upgrade, downgrade, price target, initiates coverage, overweight, underweight, 评级, 目标价 |
| `mna` | acquire, acquisition, merger, buyout, stake, 收购, 并购 |
| `legal` | lawsuit, probe, investigation, SEC charges, antitrust, settlement, 诉讼, 调查 |
| `product` | launch, unveils, new chip, partnership, contract, 发布, 合作 |
| `insider` | insider, Form 4, sells shares, buys shares, 增持, 减持 |
| `capital` | dividend, buyback, repurchase, offering, split, 分红, 回购, 拆股 |
| `filing` | 所有 `kind="filing"` 自动加 |

### 5.4 `tvdot/sentiment.py`（词典情绪 + 独立情绪指数）

```python
def score_text(text: str) -> float | None          # -1..+1；英文以外返回 None
def label_for(value: float | None) -> str | None   # >= 0.15 利好；<= -0.15 利空；其余中性
def annotate_news(items: list[dict]) -> None        # 原地写入 sentiment / sentiment_label
def annotate_social(posts: list[dict]) -> None
def build_sentiment_index(
    news_items: list[dict] | None,
    social_posts: list[dict] | None,
    social_metrics: dict | None = None,
    *,
    engine: str = "lexicon",
    window_hours: int = 72,
    now: datetime | None = None,
) -> dict[str, Any]
```

- **词典**：内置一份金融英文正 / 负面词表（参考 Loughran-McDonald 思路，各不少于 80 个词，如 `beat, surge, record, upgrade, outperform, strong, raise, bullish, rally, breakthrough` / `miss, plunge, downgrade, lawsuit, probe, weak, cut, bearish, recall, delay, fraud, layoff`），外加股市俚语（`moon, calls, squeeze, tendies` 正向；`puts, bagholder, dump, rug` 负向，仅用于社交）。
- 否定处理：`not / no / never / without / fails to` 之后 3 个词内的情绪词取反。
- 单条得分：`raw = pos - neg`，`value = tanh(raw / 3)`；headline 权重 2，summary 权重 1。
- 中文条目（`lang="zh"`）词典不打分（`sentiment=None`），除非有 LLM 标签。
- `engine="llm"` 时：有 `llm_label` 的条目用 `利好 → +0.6 / 中性 → 0 / 利空 → -0.6`，没有则回退词典值。
- **指数**：
  - 时间衰减权重 `w_t = 0.5 ** (age_hours / 24)`（半衰期 24 小时），只统计 `window_hours` 内的条目。
  - 新闻：`kind="filing"` 不计入。社交：再乘互动权重 `log1p(max(likes,0) + 2*comments)`。
  - 子指数 `value = round(50 + 50 * 加权均值)`，范围 0..100，50 = 中性。
  - 有效样本少于 3 条时，子指数 `value=None`，`label="样本不足"`。
  - 综合 `value`：两个子指数都有效时按样本量加权平均；只有一个有效就用那一个；都无效则为 `None`。
  - `label`：`>= 60` 偏乐观；`<= 40` 偏悲观；其余中性。
- 返回结构（**固定键名**，前端 / CLI / MCP / Copilot 共用）：

```python
{
  "value": 63 | None,
  "label": "偏乐观" | "中性" | "偏悲观" | "样本不足",
  "engine": "lexicon" | "llm",
  "window_hours": 72,
  "news":   {"value": 66 | None, "label": ..., "count": 18, "bullish": 7, "neutral": 9, "bearish": 2},
  "social": {"value": 58 | None, "label": ..., "count": 41, "mention_ratio": 1.8 | None},
  "updated_at": iso,
  "disclaimer": "情绪指数仅供参考，不计入技术综合评分，不构成投资建议。",
}
```

### 5.5 `tvdot/social.py`（Reddit 舆情）

```python
def get_social_settings() -> dict[str, Any]
def fetch_social(symbol: str, *, refresh: bool = False, limit: int = 50) -> dict[str, Any]
# {
#   "symbol": "NVDA",
#   "posts": [SocialPost, ...],   # 按 likes + 2*comments 倒序取 limit 条（top posts）
#   "metrics": {
#     "mentions_24h": int, "mentions_7d": int,
#     "mention_ratio": float | None,  # mentions_24h / (mentions_7d / 7)；mentions_7d < 7 时为 None
#     "engagement_24h": int,          # 24h 内 likes + comments 合计
#     "top_communities": [{"name": "wallstreetbets", "count": 12}, ...],
#   },
#   "meta": {"fetched_at": iso, "cached": bool, "sources": {"reddit": {...}, "x": {"status": "not_implemented"}, ...}}
# }
def test_social_provider(provider: str = "reddit") -> dict[str, Any]
```

- **代码匹配校验**（防误匹配，例如 `AI`、`ALL`、`NOW`、`IT` 这类常用词代码）：标题或正文必须匹配 `\$SYMBOL\b`，或大写的 `\bSYMBOL\b`（区分大小写），或公司短名（不区分大小写）。代码长度 ≤ 2，或在 `web_server.TICKER_STOPWORDS` 风格的常用词表中（在 social.py 内复制一份小表，**不要 import web_server**）时，只接受 `$SYMBOL` 或公司短名。
- **降噪**：丢弃 `over_18`、`stickied`、作者 `[deleted]` / `AutoModerator`、`score < SOCIAL_MIN_SCORE`、一帖出现超过 5 个不同 `$CASHTAG` 的帖子，以及含推广词（`discord.gg`、`telegram`、`t.me/`、`join my`、`free signals`、`pump`）的帖子；标题规范化后完全相同的只保留一条。
- `cashtags` 用 `\$([A-Z]{1,5})\b` 提取。

### 5.6 `tvdot/news_llm.py`（多模型中文摘要，不局限于 Codex）

设计原则：**news_llm.py 不 import web_server**，LLM 调用通过依赖注入完成，便于测试并避免循环引用。

```python
CompleteFn = Callable[[str, list[dict[str, str]]], Awaitable[str]]   # (system_prompt, messages) -> 完整文本

def get_news_llm_settings() -> dict[str, Any]   # 解析 NEWS_LLM_* 覆盖项（见第 3 节）
async def summarize_news(
    items: list[dict],
    complete: CompleteFn,
    *,
    model_key: str,             # 例如 "deepseek:deepseek-chat"，用作缓存 key 的一部分
    max_items: int = 20,
    cache_path: Path,           # outputs/news_llm_cache.json
) -> dict[str, Any]             # {"updated": n, "cached": m, "failed": k, "error": "" }，并原地写入 zh_headline / zh_summary / llm_label
```

- **批量单次调用**：把所有未命中缓存的条目编号后放进**一个 prompt**（`[{"i": 1, "headline": ..., "summary": ..., "source": ...}]`），要求模型**只输出 JSON 数组** `[{"i":1,"zh_headline":"...","zh_summary":"...","label":"利好|中性|利空"}]`。
- system prompt 要点：「你是美股新闻编辑。把英文财经新闻翻译成简洁准确的中文标题（≤40 字）和一句话摘要（≤60 字），并判断对该股票是利好、中性还是利空。不得编造原文没有的信息。只输出 JSON。」
- 解析容错：先去掉 ```json 代码围栏，再截取第一个 `[` 到最后一个 `]`，`json.loads`；失败则本次 `failed=len(batch)`，不抛异常、不影响新闻主流程。`label` 不在三个合法值内时置 `None`。
- 已是中文（`lang="zh"`）的条目跳过翻译，只判断标签。
- **缓存**：`outputs/news_llm_cache.json`，结构 `{"version": 1, "entries": {"<model_key>|<item.id>": {"zh_headline", "zh_summary", "llm_label", "created_at"}}}`；读写加 `threading.Lock`，先写临时文件再 `os.replace` 原子落盘；超过 3000 条时按 `created_at` 删掉最旧的；超过 14 天的条目视为过期。
- **`web_server.py` 中提供 `_llm_complete_text(cfg, system_prompt, messages) -> str`**（新函数，复用现有分发逻辑）：
  - `provider in LOCAL_AGENT_PROVIDERS`（`codex` / `antigravity`）→ `build_agent_prompt` + `stream_codex` / `stream_antigravity`，拼接所有 chunk；
  - `provider == "anthropic"` → `_stream_anthropic_compat`；
  - 其余（`openai` / `gemini` / `deepseek` / `ollama` 等 OpenAI 兼容）→ `_stream_openai_compat`；
  - 用 `async with aclosing(stream)` 收集，整体超时 120 秒。
- **`_news_llm_cfg()`**（web_server.py 新函数）：`NEWS_LLM_PROVIDER` 为空时直接返回 `_llm_settings()`；否则用 `_resolve_llm_settings(provider=NEWS_LLM_PROVIDER, api_key=NEWS_LLM_API_KEY 或（同 provider 时）LLM_API_KEY, base_url=..., model=NEWS_LLM_MODEL, cli_path=LLM_CLI_PATH, effort="low", attach_chart=False)`。`_is_llm_ready()` 为假时摘要接口返回 `{"ok": false, "error": "未配置可用的大模型"}`。
- `model_key = f"{cfg['provider']}:{cfg['model']}"`。

---

## 6. Web 后端接口规范（`tvdot/web_server.py`）

所有阻塞调用用 `await asyncio.to_thread(...)`。参数都要做范围校验，非法 symbol（不匹配 `^[A-Za-z0-9.\-^=]{1,15}$`）返回 422。

| 方法 & 路径 | 参数 | 返回 |
| :--- | :--- | :--- |
| `GET /api/news` | `symbol`, `days?`, `limit?`, `sources?`（逗号分隔）, `refresh?=false` | `fetch_news()` 结果；若 `NEWS_LLM_SUMMARY=true` 且 LLM 可用，先套用缓存里已有的中文摘要（**不在这个请求里同步调用 LLM**，避免阻塞） |
| `POST /api/news/summarize` | body `{symbol, days?, ids?: list[str]}` | 调 `summarize_news`，返回 `{"ok", "updated", "cached", "failed", "items": [...更新后的条目], "model": badge}` |
| `GET /api/social` | `symbol`, `refresh?=false` | `fetch_social()` 结果 |
| `GET /api/sentiment` | `symbol`, `refresh?=false` | `{"symbol", "sentiment_index": build_sentiment_index(...)}`（内部复用 news / social 缓存） |
| `GET /api/news/config` | — | 当前配置（所有 Key 经 `_mask_key()` 处理）+ 每个源 `configured: bool` |
| `POST /api/news/config` | Pydantic `NewsConfigUpdate`（第 3 节全部字段，均可选；Key 字段为空字符串表示不修改，传 `"__clear__"` 表示清空） | 用 `_persist_env_updates()` 写入并同步 `os.environ`；返回新配置 |
| `POST /api/news/test` | body `{provider, symbol?}`，provider ∈ 新闻 5 源 + `reddit` + `llm` | `{"ok", "message", "count"}`；`llm` 用固定的 1 条假新闻试跑摘要 |

`NEWS_LLM_SUMMARY=true` 时的自动摘要：`GET /api/news` 返回后，用 `asyncio.create_task` 在后台对未缓存条目跑一次 `summarize_news`（同一 symbol 同时只跑一个任务，用 `dict[str, asyncio.Task]` 防重入）；前端在 5 秒后再拉一次 `/api/news` 即可拿到中文结果。

---

## 7. AI Copilot 集成（`api_agent_chat`）

1. 新增 `_detect_news_intent(text: str) -> bool`：关键词（中英文、不区分大小写）`新闻, 消息, 资讯, 公告, 舆情, 情绪, 为什么涨, 为什么跌, 为啥涨, 为啥跌, 发生了什么, 利好, 利空, 财报, reddit, news, headline, why up, why down, sentiment`。
2. 在现有第 5 步（Alert intent）之后、`_detect_opend_intent` 之前插入「新闻意图」分支：
   - `yield step_sse(f"拉取 {primary} 近 3 日新闻、公告与 Reddit 舆情...")`
   - `asyncio.to_thread(fetch_news, primary, 3, 12)`、`asyncio.to_thread(fetch_social, primary)`，然后 `build_sentiment_index(...)`；任一失败只 `step_sse` 提示，不中断。
   - `tool_sections.append("### {primary} 近期新闻与公告（3 日）\n" + JSON)`，每条只放 `published_at, source, headline, zh_headline, summary[:300], tags, sentiment_label, url`。
   - `tool_sections.append("### {primary} 市场情绪参考（不计入技术评分）\n" + JSON(sentiment_index + social.metrics + top 5 posts 的 title/likes/comments/community))`。
   - `deterministic_parts.append(format_news_markdown(...))`（离线规则模式也能看到新闻列表和情绪指数）。
3. 未命中新闻意图时：**只从缓存读取**（`_cache_get` 命中才用，不发网络请求）最多 3 条标题，追加到 `tool_sections`，标题为「### {primary} 最新要闻（缓存）」；缓存未命中则什么都不做。
4. 在现有 `system_prompt` 末尾**追加**一句（不改动原有文字）：「若提供了新闻与市场情绪参考：引用新闻时注明来源和时间；情绪指数仅作为背景参考，不得用它修正或替代技术综合评分。」
5. `format_news_markdown(news_result, social_result, sentiment_index) -> str` 放在 `tvdot/news.py`，CLI / MCP 共用：输出情绪指数一行（带免责声明）+ 新闻表格（时间 | 来源 | 标题 | 标签 | 情绪）+ Reddit 热帖 Top 5。

---

## 8. CLI 与 MCP 规范

### 8.1 `tvdot/cli.py`
- `tvdot news SYMBOL [--days 7] [--limit 30] [--sources yahoo,google] [--refresh] [--zh] [--json]`
  - `--zh`：调用 LLM 生成中文摘要。在 `_cmd_news` 内部**惰性** import：`from tvdot.web_server import _news_llm_cfg, _llm_complete_text, _is_llm_ready`，用 `asyncio.run()` 执行；LLM 不可用时打印提示并继续输出英文结果。
- `tvdot news --watchlist [GROUP]`：读取本地自选股（复用 `tvdot.watchlist.get_watchlist_snapshot`），**最多 20 只**，串行拉取（每只间隔 0.5 秒），每只只显示前 3 条标题。
- `tvdot social SYMBOL [--refresh] [--json]`
- `tvdot sentiment SYMBOL [--json]`
- 非 `--json` 时输出 `format_news_markdown` 的结果。

### 8.2 `tvdot/mcp_server.py`
```python
@mcp.tool()
def us_stock_news(symbol: str, days: int = 7, limit: int = 20) -> str      # Markdown + 末尾附 JSON 代码块
@mcp.tool()
def us_stock_social(symbol: str) -> str
@mcp.tool()
def us_stock_sentiment(symbol: str) -> str   # 输出中必须包含 disclaimer
```
MCP 工具不调用 LLM 摘要（远程部署时不应消耗本地模型）。

---

## 9. Web UI 改造规范（`tvdot/web_ui/`）

1. **底部 Dock 新增 Tab**：在 `自选股` 和 `指标明细` 之间插入
   `<button type="button" class="dock-tab" data-tab="news">新闻资讯 <span id="news-count-badge" class="dock-count">0</span></button>`，以及对应面板 `<div id="tab-news" class="dock-panel">`，其中包含：
   - 工具栏：子页切换 `#news-sub-news`（新闻）/ `#news-sub-filings`（公告）/ `#news-sub-social`（Reddit 舆情）；来源多选过滤 `#news-source-filter`；标签过滤 `#news-tag-filter`；`#news-refresh-btn`（↻ 刷新，带 `refresh=true`）；`#news-zh-btn`（生成中文摘要；LLM 未就绪时 disabled 并用 title 提示原因）；状态文本 `#news-status`。
   - 列表容器 `#news-list-wrap`：每条显示 相对时间 · 来源 · provider 小徽标 · 情绪色点（利好绿 / 中性灰 / 利空红）· 标签 chips；标题为外链；有 `zh_headline` 时中文标题在上、英文原标题在下（灰色小字）；摘要默认折叠两行，点击展开。
   - Reddit 子页：顶部显示指标条（24h 提及、7 日均值倍数 `mention_ratio`、24h 互动量、热门板块），下面是热帖列表（板块 · 赞 · 评论 · 时间 · 标题外链）。Reddit 未配置时显示引导文案和「去设置」按钮（打开设置弹窗「新闻与舆情」Tab）。
   - 每个源的状态（`meta.sources`）以小字显示在底部，例如「yahoo ✓10 · alpaca 未配置 · sec ✓3」。
2. **HUD（`#sb-brief`）新增两张卡**，放在 `#brief-narrative` 之后：
   - **情绪指数卡** `#sentiment-card`：标题「情绪指数（参考）」，右上角小字「不计入综合评分」；横向 0–100 刻度条（`#sent-bar`，50 为中线），分别显示新闻 / 社交子指数与样本数；`value=None` 时显示「样本不足」。底部显示 `disclaimer`。**样式和位置必须与技术评分 `#brief-bias-pill` 区分开**，不要使用相同的颜色体系。
   - **最新要闻卡** `#news-brief-card`：最多 3 条标题（优先中文），点击「更多」切到 Dock 新闻 Tab。
3. **加载时机**：在 `refreshAll()` 末尾**非阻塞**调用 `loadNewsBundle(symbol)`（`Promise.allSettled([news, social, sentiment])`），不得 `await` 阻塞主图渲染。symbol 切换时用 `AbortController` 取消上一次请求，并用 `state.newsSymbol` 防止旧结果覆盖新结果。新闻不随 K 线周期切换而重新拉取（只在 symbol 变化或手动刷新时拉取），并且每 5 分钟自动刷新一次（页面不可见时 `document.hidden` 跳过）。
4. **设置弹窗**：新增 `<button type="button" class="modal-tab-btn" data-modal-tab="news">新闻与舆情</button>` 和 `<form id="news-config-form" class="modal-body hidden">`：
   - 新闻源勾选（5 个）、`FINNHUB_API_KEY`、`SEC_USER_AGENT`、默认天数 / 条数、Google 中文开关；
   - Reddit：`CLIENT_ID`、`CLIENT_SECRET`、`USER_AGENT`、板块列表、最低赞数，附官方创建应用的说明链接；
   - X / xAI / StockTwits：灰色只读区块，写「后续支持（需官方 API 授权）」；
   - 中文摘要：自动摘要开关、情绪引擎（词典 / LLM）、摘要模型提供商（下拉：「复用 AI 模型配置」+ 现有 provider 列表）、模型名、API Key、Base URL；
   - 每个源一个「测试」按钮（调 `POST /api/news/test`），结果用 `res.ok && out.ok` 判断，失败时标红显示 `out.error || out.detail`；
   - Key 输入框显示掩码占位，留空表示不修改。
5. 所有动态文本走 `escapeHtml()`；URL 先用 `new URL()` 校验协议是 `http:` / `https:`，否则不渲染链接。
6. `styles.css` 新增 `.news-item`、`.news-meta`、`.news-tag`、`.news-zh`、`.news-orig`、`.sent-dot.bull|neutral|bear`、`.sent-card`、`.sent-bar`、`.social-metrics` 等，沿用现有暗色主题变量。

---

## 10. 单元测试规范

新增三个测试文件，全部 Mock 网络和 LLM：

- **`tests/test_news.py`**
  - 5 个适配器各自用固定的假响应（Yahoo 新旧两种结构、Alpaca JSON、Finnhub JSON、Google RSS XML 字符串、SEC tickers + submissions JSON）验证字段映射和 UTC 时间转换。
  - 去重：同 URL 不同 query 参数、标题仅差 `" - Reuters"` 后缀、相似度 ≥ 0.90 → 合并为一条，`providers` 合并，主记录按优先级选取。
  - 单个源抛异常 / 超时 → 其他源正常，`meta.sources[x].status == "error"`。
  - `_check_blocked`：403、429、含 `Just a moment` 的 HTML → `status == "unavailable"`，且同一请求**只调用一次**（断言 mock 调用次数，确保没有重试）。
  - 未配置 Key 的 Alpaca / Finnhub → `skipped`，**不发起** HTTP 请求。
  - 缓存：第二次调用不再触发适配器；`refresh=True` 时触发。
  - 标签规则若干用例；非美股代码时 SEC 被跳过。
- **`tests/test_social_sentiment.py`**
  - Reddit Token 获取和缓存（第二次不再 POST）、搜索结果映射、降噪规则（NSFW、置顶、AutoModerator、多 cashtag、推广词、低赞）。
  - 短代码 `AI` 只接受 `$AI` 或公司名；`mention_ratio` 计算，以及 `mentions_7d < 7` 时为 None。
  - `x` / `xai` / `stocktwits` 返回 `not_implemented` 且不发请求。
  - 词典打分：正 / 负 / 否定翻转 / 中文返回 None；`build_sentiment_index`：时间衰减、样本不足、新闻 + 社交加权、`filing` 不计入、`engine="llm"` 时用 LLM 标签。
  - **隔离守护测试**（必须有）：
    1. 构造固定的 OHLCV DataFrame，先算一次 `compute_signal_summary(df, "TEST")["score"]`；然后 `import tvdot.news, tvdot.social, tvdot.sentiment`，并 patch `fetch_news` / `fetch_social` 返回极端利好或利空的数据，再算一次 → 两次 `score` 完全相等。
    2. 用 `ast` 解析 `tvdot/indicators.py`、`tvdot/screener.py`、`tvdot/backtest.py`、`tvdot/analyze.py`，断言其中不存在对 `tvdot.news` / `tvdot.social` / `tvdot.sentiment` / `tvdot.news_llm` 的 import。
    3. 断言 `build_sentiment_index` 的返回字典里不存在 `"score"` 键。
- **`tests/test_news_llm.py`**
  - 假 `complete` 函数返回带 ```json 代码围栏的数组 → 正确写入 `zh_headline` / `zh_summary` / `llm_label`。
  - 返回非法 JSON → `failed == n`，不抛异常，条目保持 None。
  - 缓存命中时不调用 `complete`（断言调用次数为 0）；`model_key` 不同则不命中。
  - 缓存原子写入和条目上限裁剪。
  - `_news_llm_cfg`：`NEWS_LLM_PROVIDER` 为空时等于 `_llm_settings()`；设为 `deepseek` 时使用 `NEWS_LLM_MODEL` / `NEWS_LLM_API_KEY`。
  - `_llm_complete_text` 分别对 `codex`、`anthropic`、`openai` 兼容三条路径 patch 底层流函数，验证 chunk 拼接。
- **Web 接口测试**（可放在 `tests/test_news.py`，使用 `fastapi.testclient.TestClient`，patch 掉 `fetch_news` / `fetch_social`）：`/api/news`、`/api/social`、`/api/sentiment`、`/api/news/config`（Key 掩码、`__clear__`，并 patch `_persist_env_updates` 防止写真实 `.env`）、`/api/news/test`、非法 symbol 返回 422。
- **Copilot**：patch 掉 `analyze_symbol`、`fetch_news`、`fetch_social`，并让 `_is_llm_ready` 返回 False（离线模式），验证问「NVDA 为什么跌」时输出的 SSE 中包含新闻步骤文案和新闻表格；问普通问题时不调用 `fetch_news`。

---

## 11. 分阶段实施里程碑（M1–M7）

| 阶段 | 改动文件 | 核心交付与验收重点 | 阶段验证命令 |
| :--- | :--- | :--- | :--- |
| **M1：新闻聚合核心** | 新增 `tvdot/news.py`、`tests/test_news.py` | 统一模型、5 个适配器、并发合并、去重、标签、验证页识别、分源缓存 | `.venv/bin/python -m unittest tests.test_news -v` |
| **M2：情绪指数** | 新增 `tvdot/sentiment.py`、`tests/test_social_sentiment.py`（情绪部分） | 词典打分、否定处理、`build_sentiment_index`、**隔离守护测试** | `.venv/bin/python -m unittest tests.test_social_sentiment -v` |
| **M3：Reddit 社交舆情** | 新增 `tvdot/social.py`，扩充 `tests/test_social_sentiment.py` | OAuth Token、搜索、代码匹配校验、降噪、聚合指标、X/xAI/StockTwits 占位 | 同上 + 全量单测 |
| **M4：多模型中文摘要** | 新增 `tvdot/news_llm.py`、`tests/test_news_llm.py`；`web_server.py` 新增 `_llm_complete_text`、`_news_llm_cfg` | 批量 JSON 摘要、容错解析、原子缓存、provider 覆盖（Codex / Antigravity / OpenAI 兼容 / DeepSeek / Gemini / Anthropic / Ollama） | `.venv/bin/python -m unittest tests.test_news_llm -v` |
| **M5：Web API、Copilot、CLI、MCP** | `tvdot/web_server.py`、`tvdot/cli.py`、`tvdot/mcp_server.py`，扩充测试 | 第 6、7、8 节全部接口；Copilot 新闻意图和情绪上下文；system prompt 追加约束 | `.venv/bin/python -m unittest discover -s tests -v` |
| **M6：Web UI** | `tvdot/web_ui/index.html`、`app.js`、`styles.css` | 新闻 Dock Tab（新闻 / 公告 / Reddit）、HUD 情绪卡与要闻卡、设置弹窗、非阻塞加载、AbortController、XSS 与 URL 校验 | `node --check tvdot/web_ui/app.js` + 全量单测 |
| **M7：文档与总验收** | `README.md`（新增「新闻资讯与社交舆情」章节：数据源、配置项、Reddit 应用创建步骤、情绪指数不计入评分的说明、合规说明）、`.env` 示例说明 | 全量单测 + CLI 冒烟 + 静态约束自检 | 见下方清单 |

### 最终验收命令清单
```bash
# 1. 全量单元测试（原有 188 项 + 新增测试必须全部通过）
.venv/bin/python -m unittest discover -s tests -v

# 2. 前端 JS 语法检查
node --check tvdot/web_ui/app.js

# 3. CLI 冒烟检查
.venv/bin/python -m tvdot.cli news --help
.venv/bin/python -m tvdot.cli social --help
.venv/bin/python -m tvdot.cli sentiment --help

# 4. 情绪与技术评分隔离自检（应无输出）
grep -nE "tvdot\.(news|social|sentiment|news_llm)|from \.(news|social|sentiment|news_llm)" \
  tvdot/indicators.py tvdot/screener.py tvdot/backtest.py tvdot/analyze.py

# 5. 合规自检：不得出现爬虫 / 无头浏览器 / 非官方 X 库（应无输出）
grep -rniE "twscrape|snscrape|nitter|playwright|selenium|undetected|cloudscraper" tvdot/ pyproject.toml requirements.txt

# 6. 未新增强制依赖
git diff --stat pyproject.toml requirements.txt
```

（可选的人工联网冒烟，由用户自行执行，不属于自动测试：`.venv/bin/python -m tvdot.cli news NVDA --days 3`。）
