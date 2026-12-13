# 薯鸡 Bot 接入方案（新闻板块 / 情绪指数）

> 规划：Antigravity · Claude（`claude-sonnet-5-5-high`），2026-12-13。
> 工程落地：本仓库的编码会话。
> 当前状态：**已实现 v1（新闻源 `shuji`）**。契约见 §0.1，与初版规划的差异见 §0.2。

---

## 0.1 实测契约（2026-12-13，已写进 `tvdot/shuji.py`）

- `GET https://la-1.kano520.com/api/v1/news/stream/`，`Authorization: Bearer <SHUJI_API_KEY>`，
  响应 `text/event-stream`；`retry: 3000` + 约 12 秒一条 `: heartbeat`。
- 帧：`id: <int>` / `event: news` / `data: <单行 JSON>`。字段：`id`、`source_name`、`grp`、
  `title`、`summary`、`url`（可为空）、`published_at`/`first_seen_at`（`YYYY-MM-DD HH:MM:SS UTC`，
  少数只有日期）、`matched_keywords`、`is_chinese`。
- 续传：`Last-Event-ID` = 「该编号之后」；不带该头只推最新一条；`0` 从 id=1 全量回放（实测
  ~500 条/秒）；未来编号会静默；`-1`/`abc` → 400。**不支持任何查询参数**。
- 401/403 → 长冷却；429 看 `Retry-After`；无 URL：`mx_aggregate` 100% 为空，`sec_us` 部分为空；
  `published_at` 与 `id` 不同序，存在几个月前的回填旧闻。
- 量级：~190 条/小时（峰值 578），3 天样例 4954 条，其中 75% 中文。

## 0.2 与初版规划的差异（已落地）

| 项 | 初版规划 | 落地 |
| :--- | :--- | :--- |
| 采集 | 每次按 symbol 开流 / 后台线程 | **进程内单例按需有界拉流**：探测最新 id → 回补 1000 条 → 静默即停，所有 symbol 共享缓冲 |
| 默认 | `DEFAULT_SOURCES` 加 `shuji` | **保持 opt-in**：不改默认源，未配置 Key 的用户零请求、零噪声 |
| 无 URL | 改全局 `_filter_items` | **provider 白名单** `URL_OPTIONAL_PROVIDERS`，其他源行为不变 |
| 配置 | 再加 `SHUJI_GROUPS` / `SHUJI_ALIASES_EXTRA` | 本期不做，减少旋钮；分组与别名是代码常量 |
| 持久化 | 可选 | 不做；重启后重新回补 |
| 市场快讯面 | M5 可选 | 不做 |
| base URL / 时区 | 可配 | **写死常量**：域名与 `UTC` 是契约事实，不开配置口 |

---

## 0. 结论先行

> 下面是钉契约之前的初版规划正文，保留当时的取舍过程；**实现以 §0.1 / §0.2 为准**。
> 与本文件冲突的旧描述（如「全市场快讯不进入 fetch_news」）已被 §0.2 取代。

新增一个新闻源 provider `shuji`，厂商细节**全部**收敛在叶子模块 `tvdot/shuji.py`：
`news.py` 只多一个薄包装 + 注册项，其余（缓存、去重、标签、情绪、LLM 摘要、CLI、MCP、
Web UI、Copilot）全部复用现有链路。**全市场快讯与群聊不进入 `fetch_news`**，因此不会污染
个股情绪指数，作为后续独立数据面再评估。

三点前置判断：

1. **契约未知就不能写业务猜测。** 先有样例再写映射；`shuji.py` 的厂商字段集中在
   `_map_record` / `_REQUIRED` / `FEED_PATH` 三处，钉契约时只改这里。
2. **薯鸡内容以中文为主，而现有情绪引擎不对中文打分**（详见 §5）。默认 `lexicon` 引擎下
   接入后指数几乎不动——这是既有行为，不是 bug，但必须让 UI 说清楚。
3. **薯鸡是登录制站点**（`/` 302 → `/login/`）。适配器必须 `follow_redirects=False`，并
   单独识别「被重定向到登录页」，否则会把登录页当成功响应。**不得**抓登录表单、借用
   Cookie 或伪造 UA（`NEWS_PLAN.md` §0.3）。

---

## 1. 架构落点与取舍

| 方案 | 优点 | 缺点 | 结论 |
| :--- | :--- | :--- | :--- |
| **A. `NEWS_PROVIDERS["shuji"]` 适配器** | 缓存、并发、去重、打标、情绪、LLM 摘要、CLI、MCP、UI 来源过滤、`meta.sources` 全部零成本复用 | 要求「按 symbol 取新闻」；若厂商只有全市场流，需要客户端做相关性过滤 | **采用，只放行与该 symbol 相关的条目** |
| B. 独立「市场快讯 / 群聊」数据面 | 贴合数据形态 | 全市场快讯喂个股指数会污染它；要新增路由、子页、缓存、测试 | 后期独立面，**不喂个股指数** |
| C. 全量塞进 `fetch_news` | 最省事 | 污染个股情绪；`limit=30` 被快讯刷屏挤掉其他源 | 否决 |

### 1.1 个股指数准入规则

原则：**进入 `fetch_news` 的条目必须已被证明与该 symbol 相关。** 污染在入口挡掉，
`sentiment.py` 不需要改。

| 规则 | 内容 | 结果 |
| :--- | :--- | :--- |
| R1 | 厂商服务端按 symbol/关键词检索命中；或结构化字段 `symbols` 含本 symbol 且总数 ≤ 5 | 放行 |
| R2 | 文本命中 `$SYM`、公司别名（英文短名 / 可选中文名）、或独立大写 `SYM`（长度 > 2 且不在常用词表） | 放行 |
| R3 | 单条出现 > 3 个不同 `$CASHTAG`，视为行情综述 | 丢弃 |
| R4 | 群聊、无 symbol 命中的全市场快讯 | **永不进入 `fetch_news`** |
| R5 | 非美股代码（`*-USD`、`^*`、含 `=`、`HK./SH./SZ.` 前缀） | `skipped` |

匹配坑：中文里 ticker 常紧贴汉字（`英伟达NVDA发布`），Python 的 `\b` 对 CJK 失效，
必须用 ASCII 环视 `(?<![A-Za-z0-9$])NVDA(?![A-Za-z0-9])`。中文新闻常只写公司中文名，
靠 `_company_short_name()`（英文）召回会偏低；是否引入 `SHUJI_ALIASES` 取决于厂商是否
返回 `symbols` 字段，M0 后再定（默认不加新配置面）。

---

## 2. 数据流

```mermaid
flowchart LR
  subgraph V["薯鸡 Bot"]
    N["新闻源聚合"]
    F["快讯 / 群聊"]
  end
  subgraph S["tvdot/shuji.py（叶子模块）"]
    R["请求：鉴权 / 不跟随跳转 / 登录页识别 / 冷却"]
    M["映射：厂商字段 → make_item"]
    K["相关性过滤 R1–R5"]
  end
  subgraph W["tvdot/news.py"]
    P["_fetch_shuji 薄包装 + 注册"]
    A["fetch_news：并发 / 过滤 / 去重 / 打标"]
  end
  N --> R --> M --> K --> P --> A
  A --> SEN["annotate_news → build_sentiment_index"]
  A --> OUT["Web / CLI / MCP / Copilot"]
  F -. "后期独立面，不喂个股指数" .-> X["/api/shuji/flash"]
```

**依赖方向：** `social.py` 顶层 import `news`，`news.py` 又要注册适配器——所以
`shuji.py` **不得**在顶层 import `tvdot.news`。做法与 `news_llm.CompleteFn` 一致：
`make_item=_base_item` 由 `news.py` 注入，`shuji.py` 自带 `ShujiSkipped` /
`ShujiUnavailable`，由薄包装翻译成 `_SourceSkipped` / `_SourceUnavailable`。
这样 `shuji.py` 只依赖 `httpx`、标准库和 `market_data._cache_*`，可脱离 yfinance 单测。

---

## 3. 契约隔离：`tvdot/shuji.py`

> 本节保留规划时的形状描述；真正的请求入口、异常与测试注入点以 `tvdot/shuji.py` 为准
> （`_open_stream` 是唯一网络缝）。

```python
CONTRACT_VERSION = "unpinned"   # M0 钉死后改为样例日期
FEED_PATH = "/api/TBD/news"     # M0 钉死，代码常量（不做成环境变量）

def fetch_shuji(
    symbol, start, end, settings, *,
    make_item, aliases=(), refresh=False,
) -> list[dict[str, Any]]:
    """返回 `_base_item` 形状的 dict，已完成相关性过滤。"""

def test_connection(settings) -> dict[str, Any]:
    """最轻的已鉴权请求：证明凭证可用，而不是「今天恰好没有新闻」。"""
```

| 场景 | 异常 | `meta.sources.shuji.status` |
| :--- | :--- | :--- |
| 未配 Key、非美股代码 | `ShujiSkipped` | `skipped` |
| 401/403/429、3xx（含跳转登录页）、200 但 Content-Type 不是 JSON、HTML 响应、冷却期内 | `ShujiUnavailable` | `unavailable` |
| 5xx、超时、网络错误、非空 feed 却全部解析失败（契约漂移） | `RuntimeError` | `error` |
| 厂商返回空数组，或过滤后 0 条 | 无 | `ok` + `count=0` + note 说明漏斗 |

策略：`httpx.Timeout(8.0, connect=3.0)`、`follow_redirects=False`、只允许 `https`；
4xx 一律不重试；仅连接超时和 502/503/504 重试 1 次（退避 0.5s）；
401/403 冷却 300s，429 按 `Retry-After`（上限 900s）冷却，冷却期内不发请求——
避免 UI 5 分钟自动刷新持续撞限流。错误文案经过 `_scrub(msg, key)` 再抛出，因为
`_run_provider` 会把 `str(exc)` 原样放进 `meta.sources[*].error` 返回给前端。

---

## 4. 字段映射与两个时间陷阱

| `_base_item` 字段 | 厂商字段 | 规则 |
| :--- | :--- | :--- |
| `provider` / `kind` | — | 固定 `"shuji"` / `"news"` |
| `id` | `<id>` | 须稳定且跨 channel 唯一（手动摘要缓存以它为键，漂移会导致重复调用） |
| `headline` | `<title>` | 去 HTML、截 200 字；快讯无标题取正文首句 |
| `summary` | `<digest>`/`<content>` | 只取摘要，**不存正文** |
| `url` | `<origin_url>` | 必须是 http(s)；**无 URL 的条目直接丢弃**（`_filter_items` 本来就会丢，不要为此改全局规则） |
| `source` | `<origin_name>` | 原始媒体名，缺省 `薯鸡Bot` |
| `published_at` | `<time>` | 见下 |
| `lang` | `<lang>`；无则按 CJK 占比判断 | `_base_item` 只认 `zh`/`en` |
| `related` | `<symbols>` | 列表或逗号串均可 |
| `image` | `<thumb>` | 可空 |

**时间陷阱 1（时区）：** `news._parse_datetime_utc` 把无时区时间当 UTC。若薯鸡返回北京时间
`"2026-12-13 13:21:51"`，会偏差 8 小时——条目落到未来，被 `_filter_items` 的
`now + 5min` 上限**静默丢弃**。适配器必须用显式 `SHUJI_TZ`（`zoneinfo`，默认 `UTC`，
M0 按样例设定）先本地化，再交给 `_base_item`。

**时间陷阱 2（毫秒）：** `_parse_datetime_utc` 把 `\d{9,13}` 的字符串当**秒**时间戳，
13 位毫秒会 `ValueError` 后返回 `None`。适配器自己判断 `> 1e11` 并除以 1000。

---

## 5. 中文内容与情绪引擎

既有行为（`tvdot/sentiment.py`）：`_news_value` 对 `lang=="zh"` 直接返回 `None`；
`_raw_counts` 遇到任何 CJK 字符也返回 `None`；只有 `engine=="llm"` 且条目带 `llm_label`
时中文才参与（±0.6）。`annotate_news` 给中文条目写 `sentiment=None`。

直接后果：**默认 `lexicon` 引擎下，薯鸡条目展示但不进入指数**。要让中文进指数，只有
`NEWS_SENTIMENT_ENGINE=llm` + 已生成的中文摘要标签这一条路。

接入前该路径是断的，本次已修三处（每个修复都直接决定薯鸡能不能被计入）：

1. **缓存标签读不到**（`web_server.py` `_apply_news_llm_cache`，新增）：
   - 旧行为：`/api/news` 只在 `NEWS_LLM_SUMMARY=true` 时应用缓存，而该开关的语义是
     **是否自动生成**摘要，不是是否读取；手动生成的摘要刷新页面后就消失了。
   - 旧行为：`/api/sentiment` 从不应用缓存，所以即便 `engine=llm`，中文条目也始终
     `llm_label=None`，指数永远不含中文新闻。
   - 新规则：**缓存是读穿透的——存在即应用**；`NEWS_LLM_SUMMARY` 只控制是否触发新的
     生成。`/api/news` 与 `/api/sentiment`（`engine==llm` 时）都调用同一个 helper，
     只读缓存、不调用模型。
2. **未评分被显示成「中性」**（`web_ui/app.js` `newsSentimentDot` / `newsItemHtml`，
   `styles.css` `.sent-dot.unscored`）：未评分 ≠ 中性（前者不进指数，后者按 0 计入），
   现在显示「未评分」+ 空心点。
3. **面板与指数口径不一致**（`sentiment.apply_llm_labels`，新增）：`engine=llm` 时指数用
   `llm_label`，但列表仍显示词典标签（中文条目则显示「未评分」）。现在 `/api/news` 与
   `/api/news/summarize` 在 `engine=llm` 时把 `llm_label` 投影到 `sentiment` /
   `sentiment_label`，UI 与指数永远一致。标签到数值的映射常量也收到 `LLM_LABEL_VALUES`
   一处，避免两份真值。

**仍存在、本期不做的：** 给 `sentiment.py` 加中文词典。分词与否定处理不可靠，需要人工
抽样校准；在拿到薯鸡真实内容分布之前不投入。届时应作为独立议题，不要在适配器里偷偷
对中文文本改 `lang` 来「骗过」英文词典。

隐私：`news_llm` 会把标题/摘要发给外部模型。薯鸡内容是否允许外发需 M0 确认；群聊内容
永不送 LLM。

---

## 6. 配置面

| 变量 | 默认 | 说明 |
| :--- | :--- | :--- |
| `SHUJI_API_KEY` | 空 | 凭证；空 → `skipped`，零请求 |
| `SHUJI_BASE_URL` | `https://la-1.kano520.com` | 必须 https，去尾部 `/`，禁止 userinfo |
| `SHUJI_TZ` | `UTC` | 厂商无时区时间的时区，M0 钉死 |
| `SHUJI_MAX_ITEMS` | `20` | `1..100`，单源上限，防止挤掉其他源的 `limit=30` 名额 |
| `SHUJI_CACHE_TTL_SECONDS` | `300` | `60..3600`，适配器级缓存 |

`NEWS_SOURCES` 的默认值**不加** `shuji`（`DEFAULT_SOURCES` 不动），保持 opt-in：
没配 Key 的用户完全感知不到这个源。

`get_news_settings()` 增加对应 `shuji_*` 键；`_news_config_payload()` 用 `_mask_key()`
回显 Key 并加 `providers.shuji.configured`；`NewsConfigUpdate` 增加同名字段，
空串=不修改、`"__clear__"`=清空（复用 `set_key`）；`SHUJI_BASE_URL` 校验失败返回 422。

UI（`#news-config-form`）：来源勾选 `data-news-src="shuji"`、`#news-shuji-key`
（password，留空不修改）、`#news-shuji-base-url`、`#news-shuji-tz`、
`#news-shuji-max-items`、以及 `data-news-test="shuji"` 测试按钮。前端只拿掩码，从不持
有明文。

**规划里有、本期明确不做的旋钮：** `SHUJI_AUTH_HEADER` / `SHUJI_AUTH_PREFIX`（鉴权方式
是代码事实，钉死后写常量即可，做成配置只会让出错更难查）、`SHUJI_CHANNELS`（v1 只做
新闻）、`SHUJI_MIN_INTERVAL_SECONDS` / `SHUJI_HOURLY_QUOTA` / 请求单飞（300s feed 缓存
已把真实请求压到 ≤12 次/小时；确认厂商配额后再决定是否需要）。

---

## 7. 可观测性

`meta.sources.shuji` 形如：

```json
{"status": "ok", "count": 3, "error": "", "elapsed_ms": 412,
 "note": "feed 87 条 → 命中 3 条（缓存）"}
```

`count` 是过滤后条数；`ok` + `count=0` 必须带 note 说明漏斗，否则用户会以为接入坏了。
仿照 `news.py` 里 `sec` 的特判，在 `fetch_news` 汇总处合并 shuji 的 note。

`/api/news/test` 通过 `provider in NEWS_PROVIDERS` 自动放行，但通用
`test_news_provider()` 会按严格相关性过滤，某天没命中就会返回「已获取 0 条」，**无法
证明鉴权通过**。因此 `test_news_provider` 加 `shuji` 分支，直接调 `test_connection()`。
不能用 `/healthz` 判断——它是公开接口，证明不了凭证有效。

UI：`renderNewsSourceStatus` 目前只显示状态词，改为把 `meta.error` 放进 `title`；
provider 徽标加 `shuji → 薯鸡` 的映射。

---

## 8. 并发与缓存

- 合并级缓存 `("news","merged",sym,days,sources)` 与适配器级 `("news","shuji",sym,days)`
  沿用 `_run_provider`，TTL 取 `max(NEWS_CACHE_TTL_SECONDS, SHUJI_CACHE_TTL_SECONDS)`，
  仿照 `google` 的写法。
- **`ThreadPoolExecutor(max_workers=5)` 必须同步改掉**（`news.py`）：加第 6 个源后，
  第 6 个任务会排队；前面的源若跑到 12s 超时，它可能整轮拿不到执行机会。规则改为
  `max_workers=max(5, len(source_list))`。
- `PROVIDER_PRIORITY["shuji"] = 4`（最低）：与 Alpaca/Finnhub 同 URL 重复时保留英文
  原源作为主记录，`providers` 合并。
- `refresh=True` 绕过缓存，但不绕过冷却；冷却期内沿用旧数据并在 note 写明。

---

## 9. 文件级改动清单

| 文件:锚点 | 变更 |
| :--- | :--- |
| `tvdot/shuji.py`（新增） | 叶子模块：`fetch_shuji` / `test_connection` / `_request` / `_map_record` / `_relevant` / 冷却 |
| `tvdot/news.py:26` | `PROVIDER_PRIORITY["shuji"] = 4` |
| `tvdot/news.py:137` | `get_news_settings()` 增加 `shuji_*` |
| `tvdot/news.py:664` | 新增 `_fetch_shuji` 薄包装并注册 |
| `tvdot/news.py:691` | shuji 的 TTL 下限 |
| `tvdot/news.py:815` | 向下传 `refresh`（`settings["refresh"] = refresh`） |
| `tvdot/news.py:851` | `max_workers=max(5, len(source_list))` |
| `tvdot/news.py:891` | shuji 的漏斗 note |
| `tvdot/news.py:934` | `test_news_provider` 的 shuji 分支 |
| `tvdot/web_server.py:2076` | `NewsConfigUpdate` 增加 `shuji_*` |
| `tvdot/web_server.py:2111` | `_news_config_payload`：掩码 + `providers.shuji` |
| `tvdot/web_server.py:2161` | `_news_config_updates`：`set_key` + base_url 校验 |
| `tvdot/web_ui/index.html:643` | 勾选、控件、测试按钮 |
| `tvdot/web_ui/app.js:254/1077/1452` | `els` 映射 / 表单回填 / 保存 payload |
| `tvdot/web_ui/app.js:1182/1242` | provider 徽标映射；来源状态带 `title` |
| `tests/test_shuji.py`（新增） | 见 §10 |
| `tests/test_news.py` | 聚合与配置接口用例 |
| `tests/test_social_sentiment.py:469` | 隔离守护列表加入 `tvdot.shuji` |

**不动：** `_base_item`、`_filter_items`、`_dedupe`、`sentiment.py`、`mcp_server.py`（自动
继承）、以及所有技术评分模块。

---

## 10. 测试计划

风格对齐现有测试：100% mock 网络（`patch.object(<模块>.httpx, "Client", ...)`）、
`patch.dict(os.environ, {...}, clear=True)`、`TestClient` + patch `_persist_env_updates`。

`tests/test_shuji.py`：

1. 映射：fixture → `id/headline/summary/url/source/published_at/lang/related/image`。
2. 时间：naive 本地时间 + `SHUJI_TZ`、毫秒、秒、无效时间。
3. 无 Key → `ShujiSkipped` 且 `httpx.Client` 未被调用。
4. 401/403/429 → `ShujiUnavailable`、调用次数 == 1；429 冷却期内不再发请求。
5. 登录页：302 / `text/html` / HTML 冒充 JSON 三种都识别；断言 `follow_redirects=False`。
6. 重试：503 一次后成功 = 2 次调用；连续 503 = `RuntimeError`；400/404 不重试。
7. 契约漂移：缺必需字段 → `RuntimeError` 且文案含字段名；空数组 → `[]`。
8. 相关性：`symbols` 命中、`$NVDA`、`英伟达NVDA发布`、中文别名、`AI` 这类短码、
   4 个 cashtag 的综述、无 URL 条目。
9. 脱敏：异常信息里不含 Key 原文。

`tests/test_news.py`：`fetch_news(sources=["shuji"])` 的 meta 形状、单源失败不影响其他源、
去重优先级、6 源并发的 `max_workers`、`test_news_provider("shuji")`、配置读写与掩码。

`tests/test_social_sentiment.py`：隔离守护加入 `tvdot.shuji`；锁定「lexicon 不计中文、
llm 计中文」的口径。

```bash
.venv/bin/python -m unittest discover -s tests        # 基线：278 tests, 4 个既有 error（无关）
node --check tvdot/web_ui/app.js
```

实测冒烟（需要用户自己的 Key，不进自动测试）：

```bash
.venv/bin/python -m tvdot.cli news NVDA --days 3 --sources shuji --json
```

---

## 11. 里程碑

| 阶段 | 内容 | 验收 |
| :--- | :--- | :--- |
| **M0 钉契约** | 用户提供文档/样例；脱敏样例存 `tests/fixtures/shuji_*.json`；填 §4 映射表、`_REQUIRED`、`FEED_PATH`、`SHUJI_TZ` | 映射表无 TBD；样例无 Token/个人信息 |
| **M1 叶子模块** | `tvdot/shuji.py` + `tests/test_shuji.py`，暂不接入 | 离线跑通 fixture；`ShujiSkipped` 时零请求 |
| **M2 接入聚合** | `news.py` 各改动（§9）+ 并发/去重用例 | `fetch_news(..., sources=["shuji"])` meta 完整；CLI 冒烟 |
| **M3 配置与 UI** | `web_server` 三处 + 设置弹窗 + 测试按钮 + 状态提示 | 配置往返、掩码、`node --check` |
| **M4 复核** | 用真实 Key 看漏斗注记，确认召回率与 `limit=30` 分配 | 面板可见、指数口径符合 §5 |
| M5（可选） | 市场快讯面 `/api/shuji/flash` 或群聊 social provider | **不喂个股指数** |

---

## 12. 风险与回滚

| 风险 | 缓解 |
| :--- | :--- |
| 契约误判 | 叶子隔离 + `_REQUIRED` 校验；非空全失败抛 `error`，不静默变空 |
| 中文召回低（只写中文公司名） | 先看厂商是否返回 `symbols`；不够再引入别名表 |
| 误召回污染个股指数 | R1–R5 + 单测；`SHUJI_MAX_ITEMS` 防刷屏 |
| 登录页被当成有效响应 | `follow_redirects=False` + 3xx/HTML/Content-Type 三重识别 |
| 时区错位被静默丢弃 | 显式 `SHUJI_TZ` + 时间单测 |
| 配额耗尽 / 被封 | feed 级缓存 + 冷却；4xx 不重试 |
| 密钥泄露 | 只走 Header；`_scrub` + `_mask_key`；配置 POST 不回显明文 |

回滚：全部增量。运行期从 `NEWS_SOURCES` 去掉 `shuji` 或在设置里清空 Key 即零请求；
代码侧 `shuji.py` 是新增文件，删掉不影响其他模块。

---

## 13. 待确认清单（不阻塞 v1；实测已覆盖大部分）

**契约**

1. API 的 base URL 与文档；若只有登录制 Web 界面、没有 Token 型 API，需要厂商明确可接入方式。
2. 鉴权头与凭证形式（`Authorization: Bearer` / `X-API-Token` / Key+Secret），有效期与续期。
3. 新闻接口的完整 URL、参数（是否支持个股/关键词检索、分页方式、单页上限）与**一段脱敏的返回样例**；无效 Token 的返回样例（JSON 401 还是 302）。
4. 记录字段：id 稳定性、标题、摘要、原文 URL、原始媒体名、语言、关联 symbols、分类、图片。
5. 时间字段格式与时区（ISO8601 带 tz？Unix 秒 / 毫秒？北京时间？）。
6. 配额与限流（小时/日、是否返回 `Retry-After`、按 Token 还是按 IP）。

**合规**

7. 是否允许缓存、展示，以及是否允许把标题/摘要发给第三方 LLM；缓存时长限制。

**产品**

8. v1 只接新闻源是否满足；群聊/快讯是否需要单独的浏览面；是否接受「中文条目在 lexicon 引擎下不计入指数」。

拿到样例后：脱敏存 fixture → 填映射表 → 更新 `FEED_PATH` / `_REQUIRED` / `_to_utc` /
`CONTRACT_VERSION` → 先写 golden 测试再实现 → 在 `NEWS_PLAN.md` 追加 shuji 一节。
