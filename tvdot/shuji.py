"""薯鸡 Bot 中文新闻流适配器（SSE 叶子模块）。

契约于 2026-12-13 实测钉死：

- ``GET https://la-1.kano520.com/api/v1/news/stream/``，``Authorization: Bearer <KEY>``。
- 响应 ``text/event-stream``：``id:`` / ``event: news`` / ``data:`` 单行 JSON，约每 12 秒一条
  ``: heartbeat`` 注释；连接后先推最新一条，之后推新增。
- 请求头 ``Last-Event-ID: <id>`` 表示「该编号之后」；不带该头只推最新一条；**不接受任何查询
  参数**（任意 ``?x=y`` 都会 400「续传编号无效。」）。
- 401/400 返回 JSON，不是 SSE。

新闻流是**全市场**中文快讯（记录里没有 symbol 字段），所以「按 symbol 取新闻」= 本地缓冲 +
相关性过滤。采集模型是进程内单例「按需有界拉流」：一次请求把缓冲追到静默为止，所有 symbol
共享同一份缓冲；不常驻线程、不持久化，冷启动用两段式回补（先取最新编号，再回补最近一段）。

本模块是叶子：只依赖标准库与 httpx，不 import ``tvdot.news`` / ``tvdot.sentiment`` /
``tvdot.web_server``。供应商字段只在这里出现，``news.py`` 只做异常翻译与 ``_base_item`` 包装。
"""

from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import html as html_lib
import json
import re
import subprocess
import sys
import threading
import time
from urllib.request import getproxies_environment, proxy_bypass_environment
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence

import httpx

BASE_URL = "https://la-1.kano520.com"
STREAM_PATH = "/api/v1/news/stream/"
RAG_PATH = "/api/v1/rag/search/"
CONTRACT_VERSION = "2026-12-13"

MODE_SSE = "sse"
MODE_RAG = "rag"
SHUJI_MODES = frozenset({MODE_SSE, MODE_RAG})
RAG_LIMIT_MIN = 1
RAG_LIMIT_MAX = 15
RAG_TIMEOUT = httpx.Timeout(8.0, connect=3.0)
SUBSCRIBE_READ_TIMEOUT = 60.0
SUBSCRIBE_BACKOFF = 5.0

# 缓冲与节流。冷启动回补 1000 条约 3 秒（实测回放 ~500 条/秒），加上探测与静默判定约 6 秒。
RING_SIZE = 5000
COLD_BACKFILL = 1000
MIN_INTERVAL = 60.0
REFRESH_INTERVAL = 15.0
QUIET_TIMEOUT = 1.5
PULL_BUDGET = 7.0
PULL_MAX_FRAMES = 3000
PULL_WAIT = 5.0
STALE_BUFFER_SECONDS = 1800.0
AUTH_COOLDOWN = 900.0
BACKOFF_MIN = 30.0
BACKOFF_MAX = 300.0

MAX_ITEMS_DEFAULT = 12
MAX_ITEMS_CAP = 50
MAX_TITLE = 200
MAX_SUMMARY = 600
NEWS_EVENTS = frozenset({"news", "message"})

STALE_PUBLISH = timedelta(hours=72)
FUTURE_SKEW = timedelta(minutes=10)

DROP_GROUPS = frozenset({"crypto_pred"})

# 美联储/宏观公告只对指数、债券、商品类代理标的展示；个股不应被宏观快讯刷屏。
MACRO_SYMBOLS = frozenset(
    {
        "SPY", "QQQ", "DIA", "IWM", "VOO", "VTI", "RSP", "MDY",
        "TLT", "IEF", "SHY", "TIP", "LQD", "HYG",
        "GLD", "IAU", "SLV", "GDX", "GDXJ",
        "USO", "UUP", "VIXY", "SMH", "SOXX", "XLE", "XLF", "XLK", "ARKK",
    }
)

# 短代码和常见英文缩写不能只凭裸字母命中（"AI"、"IT" 在财经文本里几乎都不是股票）。
AMBIGUOUS_TICKERS = frozenset(
    """
    A B C D F K M O S T V AI IT ON SO BE GO UP WE US UK EU ALL NOW KEY ARE OUT NEW ONE TWO FOR
    CEO IPO ETF GDP USA USD FED SEC CPI PPI PMI FOMC EPS ROE PE PB ATH YOY QOQ BUY SELL HOLD
    """.split()
)

# 中文别名分两档：strong 唯一性高，命中即算；weak 易与其他语义混淆，需要财经语境。
# 指数/商品代理的宏观别名也按 symbol 挂在同一张表里，所以个股拿不到「黄金」「标普」这类词。
STRONG_ALIASES: dict[str, tuple[str, ...]] = {
    "NVDA": ("英伟达", "辉达"),
    "TSLA": ("特斯拉",),
    "MSFT": ("微软",),
    "AMZN": ("亚马逊",),
    "GOOGL": ("谷歌",),
    "GOOG": ("谷歌",),
    "AVGO": ("博通",),
    "AMD": ("超威半导体",),
    "INTC": ("英特尔",),
    "MU": ("美光",),
    "TSM": ("台积电",),
    "ASML": ("阿斯麦", "艾司摩尔"),
    "QCOM": ("高通",),
    "TXN": ("德州仪器",),
    "AMAT": ("应用材料",),
    "LRCX": ("泛林",),
    "KLAC": ("科磊",),
    "ARM": ("安谋",),
    "SMCI": ("超微电脑",),
    "DELL": ("戴尔",),
    "HPQ": ("惠普",),
    "ORCL": ("甲骨文",),
    "NFLX": ("奈飞",),
    "DIS": ("迪士尼",),
    "CMCSA": ("康卡斯特",),
    "T": ("AT&T", "美国电话电报"),
    "V": ("维萨",),
    "MA": ("万事达",),
    "PYPL": ("贝宝",),
    "HOOD": ("罗宾汉",),
    "UBER": ("优步",),
    "LYFT": ("来福车",),
    "ABNB": ("爱彼迎",),
    "BABA": ("阿里巴巴",),
    "JD": ("京东",),
    "PDD": ("拼多多",),
    "BIDU": ("百度",),
    "NTES": ("网易",),
    "BILI": ("哔哩哔哩",),
    "IQ": ("爱奇艺",),
    "TCOM": ("携程",),
    "FUTU": ("富途",),
    "TIGR": ("老虎证券",),
    "EDU": ("新东方",),
    "TAL": ("好未来",),
    "BEKE": ("贝壳找房",),
    "YUMC": ("百胜中国",),
    "ZTO": ("中通快递",),
    "VIPS": ("唯品会",),
    "ATHM": ("汽车之家",),
    "JOYY": ("欢聚时代",),
    "HUYA": ("虎牙直播",),
    "DOYU": ("斗鱼直播",),
    "NIO": ("蔚来",),
    "XPEV": ("小鹏",),
    "LI": ("理想汽车",),
    "GM": ("通用汽车",),
    "F": ("福特",),
    "BA": ("波音",),
    "CAT": ("卡特彼勒",),
    "DE": ("约翰迪尔",),
    "GE": ("通用电气",),
    "LMT": ("洛克希德马丁",),
    "RTX": ("雷神技术",),
    "NOC": ("诺斯罗普",),
    "XOM": ("埃克森美孚",),
    "CVX": ("雪佛龙",),
    "COP": ("康菲",),
    "OXY": ("西方石油",),
    "SLB": ("斯伦贝谢",),
    "JPM": ("摩根大通",),
    "GS": ("高盛",),
    "MS": ("摩根士丹利",),
    "BAC": ("美国银行",),
    "C": ("花旗集团",),
    "WFC": ("富国银行",),
    "BLK": ("贝莱德",),
    "SCHW": ("嘉信理财",),
    "BRK.B": ("伯克希尔",),
    "KO": ("可口可乐",),
    "PEP": ("百事",),
    "MCD": ("麦当劳",),
    "SBUX": ("星巴克",),
    "NKE": ("耐克",),
    "WMT": ("沃尔玛",),
    "COST": ("好市多",),
    "TGT": ("塔吉特",),
    "HD": ("家得宝",),
    "PG": ("宝洁",),
    "JNJ": ("强生",),
    "PFE": ("辉瑞",),
    "MRK": ("默沙东",),
    "LLY": ("礼来",),
    "ABBV": ("艾伯维",),
    "UNH": ("联合健康",),
    "CVS": ("西维斯",),
    "TMO": ("赛默飞",),
    "DHR": ("丹纳赫",),
    "NVO": ("诺和诺德",),
    "AZN": ("阿斯利康",),
    "NVS": ("诺华",),
    "SPY": ("标普500", "标普五百"),
    "QQQ": ("纳斯达克100", "纳指"),
    "DIA": ("道琼斯", "道指"),
    "IWM": ("罗素2000",),
    "GLD": ("现货黄金",),
    "UUP": ("美元指数",),
    "GDX": ("金矿股",),
    "SMH": ("半导体ETF",),
}

WEAK_ALIASES: dict[str, tuple[str, ...]] = {
    "AAPL": ("苹果",),
    "BABA": ("阿里",),
    "BEKE": ("贝壳",),
    "HUYA": ("虎牙",),
    "DOYU": ("斗鱼",),
    "C": ("花旗",),
    "AMD": ("超威",),
    "RTX": ("雷神",),
    "SPY": ("标普",),
    "GLD": ("黄金",),
    "SLV": ("白银",),
    "TLT": ("美债",),
    "USO": ("原油",),
    "WB": ("微博",),
}

# weak 别名的反例短语：命中这些短语时该条不取用这个别名（避免「红富士苹果」「黄金周」）。
WEAK_BLOCKS: dict[str, tuple[str, ...]] = {
    "苹果": ("红富士", "苹果醋", "烟台苹果", "苹果期货", "苹果园", "苹果树", "水果", "苹果汁", "苹果酒", "苹果核"),
    "阿里": ("阿里山", "阿里木", "阿里波特"),
    "贝壳": ("贝壳粉", "贝壳类"),
    "花旗": ("花旗参",),
    "超威": ("超威电池", "超威集团"),
    "雷神": ("雷神山", "雷神索尔", "雷神之锤", "雷神游戏本"),
    "黄金": ("黄金周", "黄金时段", "黄金分割", "黄金会员", "黄金档", "黄金比例"),
    "标普": ("标普全球",),
    "白银": ("白银市", "白银案"),
}

# weak 别名必须与财经语境同现；只在纯文本（标题+摘要）里判断，不引入模型。
WEAK_CONTEXT = re.compile(
    r"股价|美股|盘前|盘后|财报|业绩|市值|公司|涨|跌|收购|回购|分析师|目标价|评级|"
    r"供应链|产业链|发布|新品|罚款|诉讼|监管|调查|反垄断|销量|出货|基金|ETF|期货|指数|"
    r"美元|避险|央行|降息|加息|通胀|iPhone|库克"
)

_HALT_TITLE_RE = re.compile(r"^[A-Z.\-]{1,8}$")
_HALT_HEADER = "Halt Date Halt Time"
_HALT_ROW_RE = re.compile(r"\b\d{2}/\d{2}/\d{4}\b")

_PREFIX_TIME_RE = re.compile(r"^\s*\d{1,2}(?:[:：]\d{1,2}){2,3}\s*[:：]?\s*")
_PREFIX_EMOJI_RE = re.compile(
    r"^\s*\d{1,2}[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u200d]+\s*[:：]?\s*"
)
_PREFIX_NUM_RE = re.compile(r"^\s*\d{1,2}\s*[:：]\s*")
_PREFIX_SPACE_RE = re.compile(r"^\s*\d{1,2}\s+(?=[【\[])")
_DISCLAIMER_RE = re.compile(r"\s*免责声明[:：].*$", re.S)
_ZERO_WIDTH_RE = re.compile(r"[\u200b-\u200d\ufeff]")
_EDITORIAL_TAG_RE = re.compile(r"\[\s*(?:加红|红包|玫瑰|加急|突发性?)\s*\]")
_WHITESPACE_RE = re.compile(r"\s+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_MEANINGFUL_RE = re.compile(r"[\w\u4e00-\u9fff]")


class ShujiNotConfigured(Exception):
    """未配置 API Key：零请求，映射为 ``skipped``。"""


class ShujiUnavailable(Exception):
    """暂时不可用（鉴权失败、限流、5xx、网络、协议漂移）。"""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


class ShujiAuthError(ShujiUnavailable):
    """Key 无效/被拒：进入长冷却，换 Key 立即解除。"""


class ShujiProtocolError(ShujiUnavailable):
    """续传编号被拒等协议错误：清空游标，下次冷启动。"""


class ShujiResponseError(RuntimeError):
    """RAG 响应结构不符合已知契约（不是网络、鉴权或限流错误）。"""


@dataclass(frozen=True)
class SseFrame:
    id: int | None
    event: str
    data: str
    retry: int | None = None


@dataclass(frozen=True)
class ShujiRecord:
    """已清洗的一条薯鸡新闻；``published`` 恒为 aware UTC。"""

    id: int
    grp: str
    source: str
    title: str
    summary: str
    url: str
    published: datetime
    first_seen: datetime
    lang: str
    halt_symbol: str | None = None


@dataclass
class _FeedState:
    items: "OrderedDict[int, ShujiRecord]" = field(default_factory=OrderedDict)
    cursor: int | None = None
    last_ok: float = 0.0
    last_error: str = ""
    last_partial: bool = False
    last_stats: dict[str, Any] = field(default_factory=dict)
    retry_at: float = 0.0
    retry_kind: str = ""
    retry_fp: str = ""
    backoff: float = 0.0


_STATE = _FeedState()
_LOCK = threading.Lock()
_PULL_LOCK = threading.Lock()
_TICKER_CACHE: dict[str, re.Pattern[str]] = {}


def _monotonic() -> float:
    return time.monotonic()


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(lo, min(hi, parsed))


def _fingerprint(api_key: str) -> str:
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()[:8]


def resolve_api_key(settings: Mapping[str, Any]) -> str:
    """优先 RADAR_API_KEY，兼容旧 SHUJI_API_KEY；不在错误或日志里回显。"""
    radar = str(settings.get("radar_api_key") or "").strip()
    if radar:
        return radar
    return str(settings.get("shuji_api_key") or "").strip()


def _api_key(settings: Mapping[str, Any]) -> str:
    return resolve_api_key(settings)


def is_rag_mode(settings: Mapping[str, Any]) -> bool:
    return str(settings.get("shuji_mode") or MODE_SSE).strip().lower() == MODE_RAG


def reset_state() -> None:
    """测试专用：清空缓冲、游标与冷却。"""
    global _STATE
    with _LOCK:
        _STATE = _FeedState()


def parse_sse(lines: Iterable[str]) -> Iterator[SseFrame]:
    """把 SSE 行流解析成帧；注释、``retry:``、未收尾的帧都不产出。"""
    frame_id: int | None = None
    event = ""
    data: list[str] = []
    retry: int | None = None
    for raw in lines:
        line = str(raw).rstrip("\r\n")
        if line == "":
            if data or event or frame_id is not None:
                yield SseFrame(frame_id, event or "message", "\n".join(data), retry)
            frame_id, event, data = None, "", []
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if name == "id":
            try:
                frame_id = int(value.strip())
            except ValueError:
                frame_id = None
        elif name == "event":
            event = value.strip()
        elif name == "data":
            data.append(value)
        elif name == "retry":
            try:
                retry = int(value.strip())
            except ValueError:
                pass


def _frame_id(frame: SseFrame) -> int | None:
    if frame.id is not None:
        return frame.id
    try:
        raw = json.loads(frame.data)
    except (TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    try:
        return int(raw.get("id"))
    except (TypeError, ValueError):
        return None


def parse_utc(value: Any) -> datetime | None:
    """解析供应商时间：``YYYY-MM-DD HH:MM:SS UTC``、仅日期、ISO、10/13 位时间戳。

    供应商把无时区时间当 UTC 发送，这里也按 UTC 解释；如果当成本地时间，条目会整体偏移
    8 小时，并被 ``news._filter_items`` 的未来上限静默丢弃。
    """
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    else:
        text = str(value or "").strip()
        if not text:
            return None
        if re.fullmatch(r"\d{10,13}", text):
            number = int(text)
            return datetime.fromtimestamp(number / 1000.0 if number > 10**11 else number, tz=timezone.utc)
        normalized = re.sub(r"\s+UTC$", "+00:00", text, flags=re.IGNORECASE).replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError:
            try:
                parsed = datetime.strptime(text, "%Y-%m-%d")
            except ValueError:
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _clean_text(value: Any, limit: int = MAX_SUMMARY) -> str:
    text = html_lib.unescape(str(value or ""))
    if "<" in text:
        text = _HTML_TAG_RE.sub(" ", text)
    text = _EDITORIAL_TAG_RE.sub(" ", text)
    text = _ZERO_WIDTH_RE.sub("", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text[:limit]


def _clean_source(value: Any) -> str:
    text = _clean_text(value, 60)
    text = re.sub(r"[（(][A-Za-z0-9& ]+[)）]", "", text).strip()
    text = re.sub(r"\s*API$", "", text, flags=re.IGNORECASE).strip()
    return text or "薯鸡"


def _safe_url(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        parsed = httpx.URL(text)
    except Exception:
        return ""
    return text if parsed.scheme in {"http", "https"} and parsed.host else ""


def _meaningful(text: str) -> bool:
    core = _MEANINGFUL_RE.findall(text or "")
    return len(core) >= 4 and not all(ch.isdigit() for ch in core)


def _strip_channel_prefix(text: str) -> str:
    """去掉 ``1:`` / ``4🐼:`` / ``1:22:14:17`` / ``1  【`` 这类多路聚合频道前缀。"""
    for pattern in (_PREFIX_TIME_RE, _PREFIX_EMOJI_RE, _PREFIX_NUM_RE, _PREFIX_SPACE_RE):
        stripped = pattern.sub("", text, count=1)
        if stripped != text:
            return stripped.strip()
    return text.strip()


def _strip_disclaimer(text: str) -> str:
    return _DISCLAIMER_RE.sub("", text).strip()


def _first_sentence(text: str, limit: int = 60) -> str:
    for chunk in re.split(r"[。！？!?；;\n]", text):
        candidate = chunk.strip(" -—|，,、")
        if _meaningful(candidate):
            candidate = re.sub(r"^[【\[]([^\]】]{1,40})[】\]]\s*", "", candidate).strip()
            if not _meaningful(candidate):
                continue
            return candidate[:limit] + ("…" if len(candidate) > limit else "")
    return ""


def _is_channel_tag(text: str) -> bool:
    return len(text) <= 8 and not re.search(r"[｜|，,。！？!?：:]", text)


def derive_title(title: str, summary: str) -> str:
    """标题可能是 ``1:`` 占位符；此时从摘要的【栏目】或首句派生。"""
    candidate = _EDITORIAL_TAG_RE.sub("", _strip_channel_prefix(title or ""))
    whole = re.fullmatch(r"【([^】]{2,80})】", candidate)
    if whole and not _is_channel_tag(whole.group(1)):
        candidate = whole.group(1).strip()
    if _meaningful(candidate):
        return candidate[:MAX_TITLE]
    body = _strip_channel_prefix(summary or "")
    match = re.match(r"^【([^】]{2,80})】\s*(.*)$", body, re.S)
    if match:
        bracket, rest = match.group(1).strip(), match.group(2).strip()
        if not _is_channel_tag(bracket) and _meaningful(bracket):
            return bracket[:MAX_TITLE]
        body = rest
    left, sep, right = body.partition("|")
    if sep and len(_MEANINGFUL_RE.findall(left)) <= 12 and _meaningful(right):
        body = right
    return _first_sentence(body)[:MAX_TITLE]


def _strip_summary(summary: str, title: str) -> str:
    text = _strip_channel_prefix(summary or "")
    text = re.sub(rf"^【?{re.escape(title)}】?\s*", "", text)
    if text.startswith(title[:24]):
        # 标题被截断（末尾补了 …）时也去掉重复的首句。
        end = re.search(r"[。！？!?；;\n]", text)
        if end:
            text = text[end.end() :].strip()
    text = re.sub(r"^【[^】]{2,80}】\s*", "", text) if text.startswith("【") else text
    text = _strip_disclaimer(text)
    return text[:MAX_SUMMARY]


def _normalize_halt(title: str, summary: str) -> tuple[str, str, str] | None:
    """sec_us 停牌表：标题是裸代码，摘要是固定表头 + 一行数据。"""
    if not _HALT_TITLE_RE.match(title or "") or not summary.startswith(_HALT_HEADER):
        return None
    symbol = title.strip().upper()
    row_match = _HALT_ROW_RE.search(summary)
    row = summary[row_match.start() :] if row_match else summary[len(_HALT_HEADER) :].strip()
    return symbol, f"{symbol} 交易暂停（Nasdaq 停牌通告）", f"停牌记录：{row.strip()}"[:300]


def normalize_record(raw: Mapping[str, Any], *, frame_id: int | None = None) -> ShujiRecord | None:
    """供应商 JSON → 清洗后的记录；不合约定就丢弃（不猜）。"""
    if not isinstance(raw, Mapping):
        return None
    rid = frame_id
    if rid is None:
        try:
            rid = int(raw.get("id"))
        except (TypeError, ValueError):
            return None
    grp = str(raw.get("grp") or "").strip()
    if grp in DROP_GROUPS:
        return None
    published = parse_utc(raw.get("published_at"))
    first_seen = parse_utc(raw.get("first_seen_at")) or published
    if published is None or first_seen is None:
        return None
    if published < first_seen - STALE_PUBLISH:
        # 供应商会给新接入的源回填几个月前的旧闻；按入库时间判断，避免旧闻冒充新消息。
        return None
    if published > first_seen + FUTURE_SKEW:
        published = first_seen
    title = _strip_disclaimer(_clean_text(raw.get("title"), MAX_TITLE))
    summary = _strip_disclaimer(_clean_text(raw.get("summary"), MAX_SUMMARY))
    halt_symbol: str | None = None
    halt = _normalize_halt(title, summary)
    if halt is not None and grp == "sec_us":
        halt_symbol, title, summary = halt
    else:
        title = derive_title(title, summary)
        if not title:
            return None
        summary = _strip_summary(summary, title)
    if not _meaningful(title):
        return None
    return ShujiRecord(
        id=rid,
        grp=grp,
        source=_clean_source(raw.get("source_name")),
        title=title,
        summary=summary,
        url=_safe_url(raw.get("url")),
        published=published,
        first_seen=first_seen,
        lang="zh" if raw.get("is_chinese") or halt_symbol else "en",
        halt_symbol=halt_symbol,
    )


def _ticker_pattern(symbol: str) -> re.Pattern[str]:
    cached = _TICKER_CACHE.get(symbol)
    if cached is not None:
        return cached
    variants = [re.escape(symbol)]
    if "." in symbol:
        variants.extend(re.escape(symbol.replace(".", sep)) for sep in ("-", "/"))
    # ASCII 环视：Python 的 \b 对 CJK 失效，「英伟达NVDA发布」必须能命中。
    pattern = re.compile(r"(?<![A-Za-z0-9$])\$?(?:" + "|".join(variants) + r")(?![A-Za-z0-9])")
    _TICKER_CACHE[symbol] = pattern
    return pattern


def _ticker_hit(text: str, symbol: str) -> bool:
    sym = symbol.upper()
    if len(sym) <= 2 or sym in AMBIGUOUS_TICKERS:
        return re.search(r"\$" + re.escape(sym) + r"(?![A-Za-z0-9])", text) is not None
    return _ticker_pattern(sym).search(text) is not None


def _weak_alias_hit(text: str, alias: str) -> bool:
    if alias not in text:
        return False
    if any(block in text for block in WEAK_BLOCKS.get(alias, ())):
        return False
    return WEAK_CONTEXT.search(text) is not None


def _name_hit(text: str, names: Sequence[str]) -> bool:
    for name in names:
        value = str(name or "").strip()
        if len(value) < 4:
            continue
        if re.search(r"(?<![A-Za-z])" + re.escape(value) + r"(?![A-Za-z])", text, re.IGNORECASE):
            return True
    return False


def _match_detail(rec: ShujiRecord, symbol: str, extra_names: Sequence[str] = ()) -> tuple[int, bool]:
    """返回 (强度 0/1/2, 是否标题命中)；2 = 标题命中，1 = 摘要命中。"""
    sym = symbol.upper()
    if rec.halt_symbol is not None:
        return (2, True) if rec.halt_symbol == sym else (0, False)
    if rec.grp == "macro_cb" and sym not in MACRO_SYMBOLS:
        return 0, False
    title, body = rec.title, rec.summary
    text = f"{title}\n{body}"
    title_hit = _ticker_hit(title, sym) or _name_hit(title, extra_names)
    strength = 2 if title_hit else (1 if _ticker_hit(body, sym) or _name_hit(body, extra_names) else 0)
    for alias in STRONG_ALIASES.get(sym, ()):
        if alias in title:
            return 2, True
        if alias in body:
            strength = max(strength, 1)
    for alias in WEAK_ALIASES.get(sym, ()):
        if not _weak_alias_hit(text, alias):
            continue
        if alias in title:
            return 2, True
        strength = max(strength, 1)
    return strength, title_hit


def match_record(rec: ShujiRecord, symbol: str, extra_names: Sequence[str] = ()) -> int:
    return _match_detail(rec, symbol, extra_names)[0]


def _roundup_symbols(text: str) -> set[str]:
    hits: set[str] = set()
    for symbol, aliases in STRONG_ALIASES.items():
        if any(alias in text for alias in aliases):
            hits.add(symbol)
    return hits


def _canonical_symbol(symbol: str) -> str:
    text = str(symbol or "").strip().upper()
    return text[3:] if text.startswith("US.") else text


def coverage_note() -> str:
    """``meta.sources.shuji.note``：说明缓冲覆盖范围，避免用户把「缓冲小」当成「没新闻」。"""
    with _LOCK:
        records = list(_STATE.items.values())
        partial = _STATE.last_partial
        error = _STATE.last_error
    if not records:
        return "本地缓冲为空（尚未成功拉取）"
    times = [rec.published for rec in records]
    start, end = min(times), max(times)
    hours = max((end - start).total_seconds() / 3600.0, 0.0)
    parts = [f"本地缓冲 {len(records)} 条（{start:%m-%d %H:%M}–{end:%m-%d %H:%M} UTC，约 {hours:.0f} 小时）"]
    if partial:
        parts.append("仍在追平，下次请求继续")
    if error:
        parts.append(f"上次拉取失败：{error}")
    parts.append("覆盖范围受缓冲限制，不等同于完整历史")
    return " · ".join(parts)


def _desktop_proxy() -> str | None:
    """HTTPX already handles environment proxies, but not GNOME's manual HTTPS proxy."""
    if sys.platform != "linux":
        return None
    proxies = getproxies_environment()
    host = httpx.URL(BASE_URL).host
    if "https" in proxies or "all" in proxies or proxy_bypass_environment(host, proxies):
        return None

    def setting(section: str, key: str) -> str:
        return subprocess.check_output(
            ["gsettings", "get", "org.gnome.system.proxy" + section, key],
            text=True, stderr=subprocess.DEVNULL, timeout=0.4,
        ).strip().strip("'")

    try:
        if setting("", "mode") != "manual":
            return None
        ignored = re.findall(r"'([^']+)'", setting("", "ignore-hosts"))
        if proxy_bypass_environment(host, {"no": ",".join(ignored)}):
            return None
        server = setting(".https", "host")
        port = int(setting(".https", "port"))
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if re.fullmatch(r"[a-zA-Z0-9.-]+", server) and 0 < port <= 65535:
        return f"http://{server}:{port}"
    return None


@contextmanager
def _open_stream(api_key: str, last_event_id: int | None, *, read_timeout: float = QUIET_TIMEOUT):
    """唯一的网络入口；测试替换这里即可完全离线。"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "text/event-stream",
        "Accept-Encoding": "identity",
        "Cache-Control": "no-cache",
    }
    if last_event_id is not None:
        headers["Last-Event-ID"] = str(last_event_id)
    timeout = httpx.Timeout(read_timeout, connect=3.0, write=3.0, pool=3.0)
    with httpx.stream(
        "GET", BASE_URL + STREAM_PATH, headers=headers, timeout=timeout, follow_redirects=False,
        proxy=_desktop_proxy(),
    ) as response:
        yield response


def _retry_after(response: Any) -> float:
    try:
        value = float(str(response.headers.get("retry-after") or "").strip())
    except (TypeError, ValueError, AttributeError):
        return BACKOFF_MIN
    return max(1.0, min(value, AUTH_COOLDOWN))


def _check_response(response: Any) -> None:
    status = int(getattr(response, "status_code", 0) or 0)
    if status in {401, 403}:
        raise ShujiAuthError("薯鸡 API Key 无效或已失效，请检查密钥")
    if status == 429:
        raise ShujiUnavailable("薯鸡请求被限流", retry_after=_retry_after(response))
    if status == 400:
        raise ShujiProtocolError("薯鸡拒绝了续传编号（HTTP 400）")
    if status >= 500:
        raise ShujiUnavailable(f"薯鸡服务端错误（HTTP {status}）")
    if status != 200:
        raise ShujiUnavailable(f"薯鸡返回异常状态（HTTP {status}）")
    content_type = str(response.headers.get("content-type") or "").lower()
    if not content_type.startswith("text/event-stream"):
        raise ShujiUnavailable("薯鸡返回的不是 SSE 新闻流")


def _probe_latest(api_key: str) -> int | None:
    """不带 Last-Event-ID 连一次，只取最新编号，然后立刻关闭。"""
    with _open_stream(api_key, None) as response:
        _check_response(response)
        try:
            for frame in parse_sse(response.iter_lines()):
                if frame.event not in NEWS_EVENTS:
                    continue
                rid = _frame_id(frame)
                if rid is not None:
                    return rid
        except httpx.ReadTimeout:
            return None
    return None


def _drain(api_key: str, from_id: int, *, reset: bool) -> tuple[list[ShujiRecord], int | None, dict[str, Any]]:
    """从 ``from_id`` 续传，读到静默/预算/条数上限为止。"""
    started = _monotonic()
    frames = 0
    bad = 0
    max_id: int | None = from_id
    partial = False
    records: list[ShujiRecord] = []
    with _open_stream(api_key, from_id) as response:
        _check_response(response)
        try:
            for frame in parse_sse(response.iter_lines()):
                if frame.event not in NEWS_EVENTS:
                    continue
                if _monotonic() - started > PULL_BUDGET or frames >= PULL_MAX_FRAMES:
                    partial = True
                    break
                frames += 1
                rid = _frame_id(frame)
                if rid is not None and (max_id is None or rid > max_id):
                    max_id = rid
                try:
                    raw = json.loads(frame.data)
                except (TypeError, ValueError):
                    bad += 1
                    continue
                record = normalize_record(raw, frame_id=rid)
                if record is not None:
                    records.append(record)
        except httpx.ReadTimeout:
            pass
        except httpx.HTTPError:
            if not frames:
                raise ShujiUnavailable("薯鸡新闻流中断") from None
            partial = True
    stats = {
        "frames": frames,
        "records": len(records),
        "bad": bad,
        "partial": partial,
        "reset": reset,
        "from_id": from_id,
        "to_id": max_id,
        "elapsed_ms": int((_monotonic() - started) * 1000),
    }
    return records, max_id, stats


def _record_failure(exc: ShujiUnavailable, fingerprint: str) -> None:
    now = _monotonic()
    with _LOCK:
        _STATE.last_error = str(exc) or type(exc).__name__
        if isinstance(exc, ShujiAuthError):
            _STATE.retry_at = now + (exc.retry_after or AUTH_COOLDOWN)
            _STATE.retry_kind = "auth"
            _STATE.retry_fp = fingerprint
            _STATE.backoff = 0.0
        elif exc.retry_after is not None:
            _STATE.retry_at = now + exc.retry_after
            _STATE.retry_kind = "rate"
            _STATE.retry_fp = fingerprint
        else:
            _STATE.backoff = min(max(BACKOFF_MIN, _STATE.backoff * 2), BACKOFF_MAX)
            _STATE.retry_at = now + _STATE.backoff
            _STATE.retry_kind = "error"
            _STATE.retry_fp = fingerprint


def _commit(records: list[ShujiRecord], max_id: int | None, stats: dict[str, Any], *, reset: bool) -> None:
    with _LOCK:
        if reset:
            _STATE.items.clear()
        for record in records:
            _STATE.items[record.id] = record
        while len(_STATE.items) > RING_SIZE:
            _STATE.items.popitem(last=False)
        if max_id is not None and (_STATE.cursor is None or max_id > _STATE.cursor):
            _STATE.cursor = max_id
        _STATE.last_ok = _monotonic()
        _STATE.last_error = ""
        _STATE.last_partial = bool(stats.get("partial"))
        _STATE.last_stats = stats
        _STATE.backoff = 0.0
        _STATE.retry_at = 0.0
        _STATE.retry_kind = ""


def _pull(api_key: str, fingerprint: str) -> None:
    with _LOCK:
        cursor = _STATE.cursor
    try:
        if cursor is None:
            latest = _probe_latest(api_key)
            if latest is None:
                raise ShujiUnavailable("连上了薯鸡新闻流，但没有收到首条新闻")
            records, max_id, stats = _drain(api_key, max(latest - COLD_BACKFILL, 0), reset=True)
        else:
            records, max_id, stats = _drain(api_key, cursor, reset=False)
    except httpx.HTTPError as exc:
        failure = ShujiUnavailable(f"连接薯鸡失败：{type(exc).__name__}")
        _record_failure(failure, fingerprint)
        raise failure from None
    except ShujiProtocolError as exc:
        with _LOCK:
            _STATE.cursor = None
        _record_failure(exc, fingerprint)
        raise
    except ShujiUnavailable as exc:
        _record_failure(exc, fingerprint)
        raise
    _commit(records, max_id, stats, reset=cursor is None)


def _ensure_fresh(api_key: str, refresh: bool) -> None:
    fingerprint = _fingerprint(api_key)
    now = _monotonic()
    interval = REFRESH_INTERVAL if refresh else MIN_INTERVAL
    with _LOCK:
        if _STATE.retry_at > now and _STATE.retry_fp == fingerprint:
            wait = max(int(_STATE.retry_at - now + 59) // 60, 1)
            if _STATE.retry_kind == "auth":
                raise ShujiAuthError(f"薯鸡 API Key 无效，已暂停请求约 {wait} 分钟", AUTH_COOLDOWN)
            if _STATE.items and now - _STATE.last_ok < STALE_BUFFER_SECONDS:
                return
            raise ShujiUnavailable(f"薯鸡暂时不可用（约 {wait} 分钟内不再重试）", _STATE.retry_at - now)
        if _STATE.last_ok and now - _STATE.last_ok < interval:
            return
        empty = not _STATE.items
    if not _PULL_LOCK.acquire(timeout=PULL_WAIT if empty else 0.05):
        if empty:
            raise ShujiUnavailable("薯鸡新闻流正在建立连接，请稍后重试")
        return
    try:
        with _LOCK:
            if _STATE.last_ok and _monotonic() - _STATE.last_ok < interval:
                return
            if _STATE.retry_at > _monotonic() and _STATE.retry_fp == fingerprint:
                # 另一个线程刚失败，本次不重复撞一次；有缓冲就用，没有就报不可用。
                if _STATE.items:
                    return
                raise ShujiUnavailable("薯鸡暂时不可用，请稍后重试")
        try:
            _pull(api_key, fingerprint)
        except ShujiAuthError:
            raise
        except ShujiUnavailable:
            # 临时故障时宁可展示半小时内的旧缓冲，也不要让面板整块消失。
            with _LOCK:
                if _STATE.items and _monotonic() - _STATE.last_ok < STALE_BUFFER_SECONDS:
                    return
            raise
    finally:
        _PULL_LOCK.release()


def fetch_items(
    symbol: str,
    start: datetime,
    end: datetime,
    settings: Mapping[str, Any],
    *,
    extra_names: Sequence[str] = (),
    refresh: bool = False,
) -> list[ShujiRecord]:
    """按 symbol 从共享缓冲里挑新闻；缓冲不足时只返回已有部分。"""
    api_key = _api_key(settings)
    if not api_key:
        raise ShujiNotConfigured("未配置 SHUJI_API_KEY 或 RADAR_API_KEY")
    _ensure_fresh(api_key, refresh)
    with _LOCK:
        snapshot = list(_STATE.items.values())
    limit = _clamp_int(settings.get("shuji_max_items"), MAX_ITEMS_DEFAULT, 1, MAX_ITEMS_CAP)
    sym = _canonical_symbol(symbol)
    latest = end + timedelta(minutes=5)
    hits: list[tuple[int, datetime, ShujiRecord]] = []
    for record in snapshot:
        if record.published < start or record.published > latest:
            continue
        strength, title_hit = _match_detail(record, sym, extra_names)
        if strength <= 0:
            continue
        if not title_hit:
            # 一条快讯同时提到十几个标的时是行情综述，不当作个股新闻。
            others = _roundup_symbols(f"{record.title}\n{record.summary}") - {sym}
            if len(others) > 8:
                continue
        hits.append((strength, record.published, record))
    hits.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [record for _, _, record in hits[:limit]]


# ---------------------------------------------------------------------------
# 按需 RAG 检索（POST /api/v1/rag/search/）。不读写本地缓冲，也不缓存结果。
# ---------------------------------------------------------------------------

RAG_RECORD_FIELDS = frozenset(
    {
        "id", "source_name", "grp", "title", "summary", "url",
        "published_at", "first_seen_at", "matched_keywords", "is_chinese",
    }
)
RAG_STRING_FIELDS = (
    "source_name", "grp", "title", "summary", "url",
    "published_at", "first_seen_at", "matched_keywords",
)


def _header_value(response: Any, name: str) -> str:
    headers = getattr(response, "headers", None)
    if headers is None:
        return ""
    try:
        items = headers.items()
    except AttributeError:
        return ""
    target = name.lower()
    for key, value in items:
        if str(key).lower() == target:
            return str(value)
    return ""


def _rag_payload(
    query: str,
    *,
    keyword: str = "",
    source: str = "",
    hours: int | None = None,
    limit: int = MAX_ITEMS_DEFAULT,
) -> dict[str, Any]:
    text = str(query or "").strip()
    if not text:
        raise ValueError("RAG 查询 query 不能为空")
    payload: dict[str, Any] = {
        "query": text,
        "limit": _clamp_int(limit, MAX_ITEMS_DEFAULT, RAG_LIMIT_MIN, RAG_LIMIT_MAX),
    }
    keyword_text = str(keyword or "").strip()
    if keyword_text:
        payload["keyword"] = keyword_text
    source_text = str(source or "").strip()
    if source_text:
        payload["source"] = source_text
    if hours is not None:
        try:
            parsed_hours = int(hours)
        except (TypeError, ValueError):
            parsed_hours = 1
        payload["hours"] = max(1, parsed_hours)
    return payload


def _check_rag_response(response: Any) -> None:
    status = int(getattr(response, "status_code", 0) or 0)
    if status == 401:
        raise ShujiAuthError("薯鸡认证失败（401），请检查密钥，保存后再测试")
    if status == 403:
        raise ShujiAuthError("薯鸡拒绝访问（403），请检查账号的 RAG / AI 权限")
    if status == 429:
        raise ShujiUnavailable("薯鸡 RAG 请求被限流", retry_after=_retry_after(response))
    if status in {400, 404, 405, 422}:
        raise ShujiProtocolError(f"薯鸡 RAG 请求被拒绝（HTTP {status}）")
    if status >= 500:
        raise ShujiUnavailable(f"薯鸡 RAG 服务端错误（HTTP {status}）")
    if status != 200:
        raise ShujiUnavailable(f"薯鸡 RAG 返回异常状态（HTTP {status}）")
    content_type = _header_value(response, "content-type").split(";", 1)[0].strip().lower()
    if content_type != "application/json" and not content_type.endswith("+json"):
        raise ShujiUnavailable("薯鸡 RAG 返回的不是 JSON 响应")


def _post_rag(api_key: str, payload: Mapping[str, Any], *, timeout: Any = None) -> Any:
    """唯一的 RAG 网络入口；测试替换这里即可完全离线。"""
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }
    client_timeout = RAG_TIMEOUT if timeout is None else timeout
    with httpx.Client(timeout=client_timeout, follow_redirects=False, proxy=_desktop_proxy()) as client:
        response = client.post(BASE_URL + RAG_PATH, headers=headers, json=dict(payload))
    _check_rag_response(response)
    try:
        body = response.json()
    except ValueError:
        raise ShujiResponseError("薯鸡 RAG 响应不是有效 JSON") from None
    return body


def _rag_dropped_by_filter(raw: Mapping[str, Any]) -> bool:
    """识别 normalize_record 的已知过滤（而非未知结构）；避免把契约漂移静默当空结果。"""
    if str(raw.get("grp") or "").strip() in DROP_GROUPS:
        return True
    published = parse_utc(raw.get("published_at"))
    first_seen = parse_utc(raw.get("first_seen_at")) or published
    if published is not None and first_seen is not None and published < first_seen - STALE_PUBLISH:
        return True
    title = _strip_disclaimer(_clean_text(raw.get("title"), MAX_TITLE))
    summary = _strip_disclaimer(_clean_text(raw.get("summary"), MAX_SUMMARY))
    return not _meaningful(derive_title(title, summary) or "")


def _parse_rag_results(payload: Any) -> list[ShujiRecord]:
    """严格校验 RAG 响应外壳，复用 normalize_record 解析单条已知结构。"""
    if not isinstance(payload, Mapping):
        raise ShujiResponseError("薯鸡 RAG 响应不是 JSON 对象")
    if "results" not in payload:
        raise ShujiResponseError("薯鸡 RAG 响应缺少 results 字段")
    raw_results = payload.get("results")
    if not isinstance(raw_results, list):
        raise ShujiResponseError("薯鸡 RAG 响应的 results 不是列表")
    records: list[ShujiRecord] = []
    for index, raw in enumerate(raw_results):
        label = f"薯鸡 RAG 第 {index + 1} 条结果"
        if not isinstance(raw, Mapping):
            raise ShujiResponseError(f"{label}不是对象")
        keys = set(raw.keys())
        missing = sorted(RAG_RECORD_FIELDS - keys)
        if missing:
            raise ShujiResponseError(f"{label}缺少字段：{', '.join(missing)}")
        raw_id = raw.get("id")
        if isinstance(raw_id, bool) or not isinstance(raw_id, int):
            raise ShujiResponseError(f"{label}的 id 不是整数")
        for field in RAG_STRING_FIELDS:
            if not isinstance(raw.get(field), str):
                raise ShujiResponseError(f"{label}的 {field} 不是字符串")
        if not isinstance(raw.get("is_chinese"), bool):
            raise ShujiResponseError(f"{label}的 is_chinese 不是布尔值")
        if not (raw.get("title", "").strip() or raw.get("summary", "").strip()):
            raise ShujiResponseError(f"{label}缺少 title/summary 内容")
        # 实网有仅提供入库时间的结果；不能把入库时间当作发布时间。
        if not raw["published_at"].strip() and parse_utc(raw["first_seen_at"]) is not None:
            continue
        record = normalize_record(raw)
        if record is None:
            if _rag_dropped_by_filter(raw):
                continue
            raise ShujiResponseError(f"{label}无法解析为已知新闻结构")
        records.append(record)
    return records


def search_rag(
    query: str,
    *,
    api_key: str,
    keyword: str = "",
    source: str = "",
    hours: int | None = None,
    limit: int = MAX_ITEMS_DEFAULT,
    timeout: Any = None,
) -> list[ShujiRecord]:
    """按需调用 RAG 检索；空 results 返回 []，结构未知抛 ShujiResponseError。"""
    key = str(api_key or "").strip()
    if not key:
        raise ShujiNotConfigured("未配置 SHUJI_API_KEY 或 RADAR_API_KEY")
    payload = _rag_payload(query, keyword=keyword, source=source, hours=hours, limit=limit)
    try:
        body = _post_rag(key, payload, timeout=timeout)
    except httpx.HTTPError as exc:
        raise ShujiUnavailable(f"连接薯鸡 RAG 失败：{type(exc).__name__}，请检查网络与 HTTPS 代理") from None
    return _parse_rag_results(body)


def fetch_rag_items(
    symbol: str,
    start: datetime,
    end: datetime,
    settings: Mapping[str, Any],
) -> list[ShujiRecord]:
    """按 symbol 与时间窗按需检索 RAG；与 SSE 缓冲完全独立，不自动回退。"""
    api_key = _api_key(settings)
    if not api_key:
        raise ShujiNotConfigured("未配置 SHUJI_API_KEY 或 RADAR_API_KEY")
    query = _canonical_symbol(symbol)
    if not query:
        raise ShujiResponseError("薯鸡 RAG 缺少查询标的")
    hours = max(1, int((end - start).total_seconds() // 3600))
    limit = _clamp_int(settings.get("shuji_max_items"), MAX_ITEMS_DEFAULT, RAG_LIMIT_MIN, RAG_LIMIT_MAX)
    records = search_rag(
        query,
        api_key=api_key,
        keyword=str(settings.get("shuji_rag_keyword") or "").strip(),
        source=str(settings.get("shuji_rag_source") or "").strip(),
        hours=hours,
        limit=limit,
    )
    latest = end + timedelta(minutes=5)
    in_window = [record for record in records if start <= record.published <= latest]
    in_window.sort(key=lambda record: record.published, reverse=True)
    return in_window[:limit]


def test_connection(
    settings: Mapping[str, Any], *, timeout: float = 3.0, symbol: str = "AAPL"
) -> dict[str, Any]:
    """证明「凭证有效且能建流/检索」，与今天有没有新闻无关；不改缓冲与冷却。"""
    api_key = _api_key(settings)
    if not api_key:
        return {"ok": False, "message": "未配置 SHUJI_API_KEY 或 RADAR_API_KEY", "count": 0}
    if is_rag_mode(settings):
        query = _canonical_symbol(symbol) or "AAPL"
        try:
            search_rag(query, api_key=api_key, limit=1, timeout=timeout)
        except ShujiAuthError as exc:
            return {"ok": False, "message": str(exc), "count": 0}
        except (ShujiUnavailable, ShujiResponseError) as exc:
            return {"ok": False, "message": str(exc), "count": 0}
        except httpx.HTTPError as exc:
            return {"ok": False, "message": f"连接失败：{type(exc).__name__}", "count": 0}
        return {"ok": True, "message": "凭证有效，RAG 按需检索可用", "count": 0}
    try:
        with _open_stream(api_key, None, read_timeout=timeout) as response:
            status = int(getattr(response, "status_code", 0) or 0)
            if status in {401, 403}:
                return {"ok": False, "message": "API Key 无效或已失效，请检查密钥", "count": 0}
            if status != 200:
                return {"ok": False, "message": f"HTTP {status}", "count": 0}
            content_type = str(response.headers.get("content-type") or "").lower()
            if not content_type.startswith("text/event-stream"):
                return {"ok": False, "message": "返回内容不是 SSE 新闻流", "count": 0}
            try:
                for frame in parse_sse(response.iter_lines()):
                    if frame.event not in NEWS_EVENTS:
                        continue
                    rid = _frame_id(frame)
                    if rid is not None:
                        return {"ok": True, "message": f"凭证有效，已连接新闻流（最新编号 {rid}）", "count": 0}
            except httpx.ReadTimeout:
                pass
            return {"ok": True, "message": "凭证有效（已建流，暂未收到新闻）", "count": 0}
    except httpx.HTTPError as exc:
        return {"ok": False, "message": f"连接失败：{type(exc).__name__}", "count": 0}
    except ShujiUnavailable as exc:
        return {"ok": False, "message": str(exc), "count": 0}


# ---------------------------------------------------------------------------
# 持续实时订阅（长连接 + 断线重连 + Last-Event-ID 续传）。不落盘、不写缓冲。
# ---------------------------------------------------------------------------


def subscribe(
    api_key: str,
    on_record: Callable[[ShujiRecord], Any],
    *,
    last_event_id: int | None = None,
    read_timeout: float = SUBSCRIBE_READ_TIMEOUT,
    max_events: int | None = None,
    max_reconnects: int | None = None,
    backoff: float = SUBSCRIBE_BACKOFF,
    sleep: Callable[[float], None] | None = None,
    on_notice: Callable[[str], None] | None = None,
) -> int | None:
    """独立实时订阅器：心跳忽略、成功处理才保存 id、断线用 Last-Event-ID 续传。

    - 首次（无 ``last_event_id``）按官方行为只收到最新一条。
    - ``on_record`` 抛错时不推进游标，重连后用旧 id 重放该条记录。
    - 401/403 或 ``expired`` 帧立即停止并提示检查密钥；不自动重置游标。
    - 不读写 ``_STATE``/本地缓冲，不写磁盘；返回值是最后成功处理的编号。
    """
    key = str(api_key or "").strip()
    if not key:
        raise ShujiNotConfigured("未配置 SHUJI_API_KEY 或 RADAR_API_KEY")
    cursor = last_event_id
    processed = 0
    reconnects = 0
    last_error: BaseException | None = None
    sleeper = sleep or time.sleep
    notice = on_notice or (lambda _message: None)

    while True:
        retry_reason = "closed"
        handler_failed = False
        try:
            with _open_stream(key, cursor, read_timeout=read_timeout) as response:
                _check_response(response)
                try:
                    for frame in parse_sse(response.iter_lines()):
                        if str(frame.event).strip().lower() == "expired":
                            raise ShujiAuthError("薯鸡 API Key 已过期，请检查密钥")
                        if frame.event not in NEWS_EVENTS:
                            continue
                        rid = _frame_id(frame)
                        try:
                            raw = json.loads(frame.data)
                        except (TypeError, ValueError):
                            raise ShujiResponseError("薯鸡推送帧不是有效 JSON") from None
                        record = normalize_record(raw, frame_id=rid)
                        if record is None:
                            if rid is not None and (cursor is None or rid > cursor):
                                cursor = rid
                            continue
                        try:
                            on_record(record)
                        except Exception as exc:
                            last_error = exc
                            handler_failed = True
                            retry_reason = "handler"
                            break
                        event_id = rid if rid is not None else record.id
                        if cursor is None or event_id > cursor:
                            cursor = event_id
                        processed += 1
                        if max_events is not None and processed >= max_events:
                            return cursor
                except httpx.ReadTimeout:
                    retry_reason = "idle"
                except httpx.HTTPError as exc:
                    last_error = exc
                    retry_reason = "network"
        except ShujiAuthError:
            raise
        except ShujiProtocolError:
            raise
        except ShujiResponseError:
            raise
        except ShujiUnavailable as exc:
            last_error = exc
            retry_reason = "unavailable"
        except httpx.HTTPError as exc:
            last_error = exc
            retry_reason = "network"

        if max_reconnects is not None and reconnects >= max_reconnects:
            if handler_failed and isinstance(last_error, Exception):
                raise last_error
            return cursor
        reconnects += 1
        delay = backoff
        if isinstance(last_error, ShujiUnavailable) and last_error.retry_after:
            delay = max(0.0, float(last_error.retry_after))
        if handler_failed:
            notice(f"单条记录处理失败，未保存编号，将从 {cursor if cursor is not None else '最新'} 重放")
        elif isinstance(last_error, Exception):
            notice(f"薯鸡实时连接中断（{type(last_error).__name__}），将从 {cursor if cursor is not None else '最新'} 续传")
        else:
            notice(f"薯鸡实时连接结束，将从 {cursor if cursor is not None else '最新'} 续传")
        if delay > 0:
            sleeper(delay)
