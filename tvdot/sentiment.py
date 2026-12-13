"""Independent lexicon sentiment engine and sentiment index (never feeds the technical score)."""

from __future__ import annotations

from datetime import datetime, timezone
import math
import re
import threading
from typing import Any

DISCLAIMER = "情绪指数仅供参考，不计入技术综合评分，不构成投资建议。"

POSITIVE_WORDS = frozenset(
    """
    beat beats beaten exceeded exceeds exceed record records surge surges surged soaring soar soars
    rally rallies rallied upgrade upgrades upgraded upgrade outperform outperforms outperformed
    strong stronger strongest raise raises raised bullish breakthrough breakthroughs growth grow
    grows grew growing profit profits profitable gain gains gained win wins winning won success
    successful succeed boost boosts boosted jump jumps jumped climb climbs climbed rise rises rose
    risen high higher highest best optimistic optimism positive improve improves improved improvement
    improvements expansion expands expanded expand momentum demand partnership partnerships contract
    contracts launch launches launched launched innovative innovation approval approved approve
    dividend dividends buyback buybacks repurchase repurchases upside outperform top milestone
    accelerating accelerate accelerates accelerated robust solid favorable favourable confident
    confidence recovery recover recovers recovered efficiency efficient earnings earnings beat
    tailwind tailwinds buyback rallying profitable resilience resilient record-breaking blowout
    smash smashes smashed outperform leader leading leader grower outperform
    """.split()
)

NEGATIVE_WORDS = frozenset(
    """
    miss misses missed plunge plunges plunged crash crashes crashed downgrade downgrades downgraded
    underperform underperforms underperformed weak weaker weakest weakness cut cuts cutting bearish
    lawsuit lawsuits probe probes investigation investigations fraud layoff layoffs recall recalls
    delay delays delayed loss losses lose loses losing decline declines declined drop drops dropped
    fall falls fell fallen low lower lowest worst pessimistic pessimism negative risk risks warning
    warns warned concern concerns slump slumps slumped selloff sell-off bankruptcy bankrupt default
    defaults debt dilution diluted short halt halted suspend suspended violate violates violation
    fine fines penalty penalties antitrust regulator regulators regulatory turmoil uncertainty
    uncertainties pressure pressures slowdown slows slowing disappointing disappointment disappoint
    worse downside sell sells selling dumped dump outflow outflows deficit shortage strike strikes
    shutdown shutdowns resign resigned resignation exodus scrutiny subpoena indictment charged
    charges charge guilty breach breaches outage outages hack hacked hacking cyberattack defect
    defects fired warning distressed distress disruption disruptions plunge collapse collapses
    collapsed lawsuit probe plunge tank tanks tanked plummet plummets plummeted
    """.split()
)

SOCIAL_POSITIVE_WORDS = frozenset(
    "moon moonshot calls squeeze squeezes tendies yolo rocket rockets bullish hodl diamond apes ape".split()
)
SOCIAL_NEGATIVE_WORDS = frozenset(
    "puts bagholder bagholders dump dumped rug rugpull rekt bearish fud tank tanks crash crasher".split()
)

_NEGATORS = frozenset(
    """
    not no never without isn't aren't wasn't weren't don't doesn't didn't won't can't cannot
    couldn't shouldn't wouldn't hasn't haven't hadn't fails
    """.split()
)
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LETTER_RE = re.compile(r"[A-Za-z]")
_TOKEN_RE = re.compile(r"[a-z']+")


def _raw_counts(text: str, *, social: bool) -> int | None:
    raw = str(text or "").strip()
    if not raw or _CJK_RE.search(raw) or not _LETTER_RE.search(raw):
        return None
    positive = POSITIVE_WORDS | SOCIAL_POSITIVE_WORDS if social else POSITIVE_WORDS
    negative = NEGATIVE_WORDS | SOCIAL_NEGATIVE_WORDS if social else NEGATIVE_WORDS
    tokens = _TOKEN_RE.findall(raw.lower())
    pos = 0
    neg = 0
    negation_remaining = 0
    for index, token in enumerate(tokens):
        if token in _NEGATORS:
            if token == "fails" and (index + 1 >= len(tokens) or tokens[index + 1] != "to"):
                continue
            negation_remaining = 3
            continue
        if token in positive:
            if negation_remaining > 0:
                neg += 1
            else:
                pos += 1
        elif token in negative:
            if negation_remaining > 0:
                pos += 1
            else:
                neg += 1
        if negation_remaining > 0:
            negation_remaining -= 1
    return pos - neg


def _value_from_raw(raw: int) -> float:
    return math.tanh(raw / 3.0)


def score_text(text: str) -> float | None:
    raw = _raw_counts(text, social=False)
    if raw is None:
        return None
    return _value_from_raw(raw)


def label_for(value: float | None) -> str | None:
    if value is None:
        return None
    if value >= 0.15:
        return "利好"
    if value <= -0.15:
        return "利空"
    return "中性"


LLM_LABEL_VALUES = {"利好": 0.6, "中性": 0.0, "利空": -0.6}


def apply_llm_labels(items: list[dict]) -> int:
    """Project LLM labels onto the displayed fields so panel and index agree.

    ``fetch_news`` always annotates with the lexicon; with ``engine="llm"`` the
    index already prefers ``llm_label``, so the panel must show the same label.
    """
    applied = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        label = item.get("llm_label")
        if label not in LLM_LABEL_VALUES:
            continue
        item["sentiment"] = LLM_LABEL_VALUES[label]
        item["sentiment_label"] = label
        applied += 1
    return applied


def _news_value(item: dict[str, Any]) -> float | None:
    if str(item.get("lang") or "en").lower() == "zh":
        return None
    headline_raw = _raw_counts(item.get("headline") or "", social=False)
    summary_raw = _raw_counts(item.get("summary") or "", social=False)
    if headline_raw is None and summary_raw is None:
        return None
    raw = 2 * (headline_raw or 0) + (summary_raw or 0)
    return _value_from_raw(raw)


def _social_value(post: dict[str, Any]) -> float | None:
    title_raw = _raw_counts(post.get("title") or "", social=True)
    text_raw = _raw_counts(post.get("text") or "", social=True)
    if title_raw is None and text_raw is None:
        return None
    raw = 2 * (title_raw or 0) + (text_raw or 0)
    return _value_from_raw(raw)


def annotate_news(items: list[dict]) -> None:
    for item in items:
        if not isinstance(item, dict):
            continue
        value = _news_value(item)
        item["sentiment"] = round(value, 4) if value is not None else None
        item["sentiment_label"] = label_for(value)


def annotate_social(posts: list[dict]) -> None:
    for post in posts:
        if not isinstance(post, dict):
            continue
        value = _social_value(post)
        post["sentiment"] = round(value, 4) if value is not None else None
        post["sentiment_label"] = label_for(value)


def _parse_published(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc) if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _value_for_engine(item: dict[str, Any], engine: str, social: bool) -> tuple[float | None, str | None]:
    mapping = LLM_LABEL_VALUES
    if engine == "llm":
        llm_label = item.get("llm_label")
        if llm_label in mapping:
            return mapping[llm_label], llm_label
    if str(item.get("lang") or "en").lower() == "zh" and not social:
        return None, None
    cached = item.get("sentiment")
    if cached is None:
        cached = _social_value(item) if social else _news_value(item)
    if cached is None:
        return None, None
    value = float(cached)
    label = item.get("sentiment_label") if item.get("sentiment_label") in mapping else label_for(value)
    return value, label


def _sub_index(entries: list[tuple[float, float, str | None]]) -> tuple[int | None, str]:
    if len(entries) < 3:
        return None, "样本不足"
    total_weight = sum(weight for weight, _, _ in entries)
    if total_weight <= 0:
        mean = sum(value for _, value, _ in entries) / len(entries)
    else:
        mean = sum(weight * value for weight, value, _ in entries) / total_weight
    value = int(round(50 + 50 * mean))
    value = max(0, min(100, value))
    label = "偏乐观" if value >= 60 else "偏悲观" if value <= 40 else "中性"
    return value, label


def _combined_label(value: int | None) -> str:
    if value is None:
        return "样本不足"
    if value >= 60:
        return "偏乐观"
    if value <= 40:
        return "偏悲观"
    return "中性"


def build_sentiment_index(
    news_items: list[dict] | None,
    social_posts: list[dict] | None,
    social_metrics: dict | None = None,
    *,
    engine: str = "lexicon",
    window_hours: int = 72,
    now: datetime | None = None,
) -> dict[str, Any]:
    active_engine = "llm" if str(engine or "").lower() == "llm" else "lexicon"
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    window = max(1, int(window_hours))

    news_entries: list[tuple[float, float, str | None]] = []
    bullish = neutral = bearish = 0
    for item in news_items or []:
        if not isinstance(item, dict) or item.get("kind") == "filing":
            continue
        published = _parse_published(item.get("published_at"))
        if published is None:
            continue
        age_hours = (current - published).total_seconds() / 3600.0
        if age_hours < 0:
            age_hours = 0.0
        if age_hours > window:
            continue
        value, label = _value_for_engine(item, active_engine, social=False)
        if value is None:
            continue
        decay = 0.5 ** (age_hours / 24.0)
        news_entries.append((decay, value, label))
        if label == "利好":
            bullish += 1
        elif label == "利空":
            bearish += 1
        elif label == "中性":
            neutral += 1

    social_entries: list[tuple[float, float, str | None]] = []
    for post in social_posts or []:
        if not isinstance(post, dict):
            continue
        published = _parse_published(post.get("created_at"))
        if published is None:
            continue
        age_hours = (current - published).total_seconds() / 3600.0
        if age_hours < 0:
            age_hours = 0.0
        if age_hours > window:
            continue
        value, label = _value_for_engine(post, active_engine, social=True)
        if value is None:
            continue
        decay = 0.5 ** (age_hours / 24.0)
        interaction = math.log1p(max(int(post.get("likes") or 0), 0) + 2 * max(int(post.get("comments") or 0), 0))
        social_entries.append((decay * interaction, value, label))

    news_value, news_label = _sub_index(news_entries)
    social_value, social_label = _sub_index(social_entries)

    news_count = len(news_entries)
    social_count = len(social_entries)
    if news_value is not None and social_value is not None:
        combined = int(round((news_value * news_count + social_value * social_count) / (news_count + social_count)))
    elif news_value is not None:
        combined = news_value
    elif social_value is not None:
        combined = social_value
    else:
        combined = None

    mention_ratio = None
    if isinstance(social_metrics, dict):
        mention_ratio = social_metrics.get("mention_ratio")

    return {
        "value": combined,
        "label": _combined_label(combined),
        "engine": active_engine,
        "window_hours": window,
        "news": {
            "value": news_value,
            "label": news_label,
            "count": news_count,
            "bullish": bullish,
            "neutral": neutral,
            "bearish": bearish,
        },
        "social": {
            "value": social_value,
            "label": social_label,
            "count": social_count,
            "mention_ratio": mention_ratio,
        },
        "updated_at": current.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "disclaimer": DISCLAIMER,
    }
