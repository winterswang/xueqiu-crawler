"""V2.0 日报统一数据结构与共享常量（接口冻结实现）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

# 降级理由枚举 → 中文可读文案（HC-08，接口冻结定稿 v2.0 唯一来源，8 个枚举）
DEMOTED_REASON_LABELS: dict[str, str] = {
    "reprint": "转载/汇编，封顶「值得关注」",
    "pnl_showoff": "晒收益/账户流水，已降到参考",
    "account_quota": "同账号限额（每日必读≤1），降至「值得关注」",
    "no_verifiable_data": "无硬数据（verifiable_facts 为空），降至「值得关注」",
    "event_merged": "同事件合并",
    "short_post": "正文过短",
    "analysis_timeout": "分析超时（SLA 守卫），降至参考",
    "llm_failed": "分析失败（LLM 异常），降至参考",
}

# 按题材裁剪后的深度评价维度：(字段键, 展示标题, emoji)
# 注：key_risks 与 outlook 在 ArticleResultV2 顶层独立存放，不进 deep_analysis
CATEGORY_DEEP_DIMENSIONS: dict[str, list[tuple[str, str, str]]] = {
    "公司研究": [
        ("business_quality", "商业模式", "📍"),
        ("management", "管理层", "👔"),
        ("competitive_position", "竞争格局", "🏔️"),
    ],
    "行业分析": [
        ("industry_logic", "行业逻辑", "🏭"),
        ("competitive_position", "竞争格局", "🏔️"),
    ],
    "宏观经济": [
        ("macro_logic", "核心逻辑", "🌐"),
    ],
    "投资理念": [
        ("core_method", "核心方法", "🧭"),
        ("investor_takeaway", "对投资者的启示", "💡"),
    ],
    "其他": [
        ("core_logic", "核心逻辑", "📌"),
        ("competitive_position", "竞争格局", "🏔️"),
        ("investor_takeaway", "启示", "💡"),
    ],
}

# 旧/通用键到按题材新键的兜底映射（当历史样本或 LLM 未切换新键时，保证内容不丢）
_LEGACY_DIM_FALLBACK: dict[str, dict[str, tuple[str, ...]]] = {
    "行业分析": {"industry_logic": ("business_quality",)},
    "宏观经济": {"macro_logic": ("core_logic", "business_quality")},
    "投资理念": {
        "core_method": ("business_quality",),
        "investor_takeaway": ("outlook",),
    },
    "其他": {"core_logic": ("business_quality", "industry_logic", "macro_logic")},
}

DEFAULT_REPORT_V2_CONFIG: dict[str, Any] = {
    "version": "v2",
    "selection": {
        "max_must_read_per_author": 1,
        "min_verifiable_facts_for_must_read": 1,
        "thin_day_max_valid": 3,
        "max_quote_chars": 40,
        "max_verifiable_facts": 5,
    },
    "dedupe": {
        "core_point_similarity_threshold": 0.8,
        "max_paragraph_chars": 220,
        "reference_summary_max_chars": 40,
        "long_sentence_min_chars": 20,
    },
    "crossday": {
        "enabled": True,
        "history_days": 7,
    },
}


def load_report_v2_config(config_path: Path | str | None = None) -> dict[str, Any]:
    """读取 config/report_v2.yaml，缺失时回退默认配置。"""
    if config_path is None:
        config_path = (
            Path(__file__).resolve().parent.parent.parent / "config" / "report_v2.yaml"
        )
    else:
        config_path = Path(config_path)

    merged = {
        "version": DEFAULT_REPORT_V2_CONFIG["version"],
        "selection": dict(DEFAULT_REPORT_V2_CONFIG["selection"]),
        "dedupe": dict(DEFAULT_REPORT_V2_CONFIG["dedupe"]),
        "crossday": dict(DEFAULT_REPORT_V2_CONFIG["crossday"]),
    }
    if config_path.exists():
        with open(config_path, encoding="utf-8") as f:
            loaded = yaml.safe_load(f) or {}
        if isinstance(loaded, dict):
            for section in ("selection", "dedupe", "crossday"):
                if isinstance(loaded.get(section), dict):
                    merged[section].update(loaded[section])
            if "version" in loaded:
                merged["version"] = loaded["version"]
    return merged


def normalize_verifiable_facts(
    raw: Any,
    max_items: int = 5,
    max_quote_chars: int = 40,
) -> list[dict[str, str]]:
    """规范化可核数据列表；无效项静默丢弃（宁缺毋滥）。"""
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        fact = str(item.get("fact") or "").strip()
        value = str(item.get("value") or "").strip()
        unit = str(item.get("unit") or "").strip()
        quote = str(item.get("quote") or "").strip()[:max_quote_chars]
        if not fact or (not value and not quote):
            continue
        out.append({"fact": fact, "value": value, "unit": unit, "quote": quote})
        if len(out) >= max_items:
            break
    return out


def prune_deep_analysis_by_category(
    deep_analysis: dict[str, Any] | None,
    category: str,
) -> dict[str, str]:
    """按 category 裁剪深度评价维度（不含 key_risks/outlook，二者顶层独立）。"""
    if not isinstance(deep_analysis, dict):
        return {}
    dims = CATEGORY_DEEP_DIMENSIONS.get(category, CATEGORY_DEEP_DIMENSIONS["其他"])
    fallback_map = _LEGACY_DIM_FALLBACK.get(category, {})
    pruned: dict[str, str] = {}
    for key, _label, _emoji in dims:
        val = (deep_analysis.get(key) or "").strip()
        if not val and key in fallback_map:
            for alt_key in fallback_map[key]:
                val = (deep_analysis.get(alt_key) or "").strip()
                if val:
                    break
        if val:
            pruned[key] = val
    return pruned


@dataclass
class ArticleResultV2:
    """V2.0 单篇文章的冻结中间结构（接口冻结定稿 v2.0）。"""

    id: str
    uid: str
    article_id: str
    author: str
    title: str
    url: str
    raw_title: str | None = None
    publish_ts: str | None = None
    publish_time_raw: str = ""
    word_count: int = 0
    content_chars: int = 0
    analyzed_content_chars: int = 0
    truncated: bool = False
    truncated_at: int | None = None
    truncated_limit: int = 16000
    content_source: str = "full"
    quality_passed: bool = True
    issues: list[str] = field(default_factory=list)
    stocks: list[str] = field(default_factory=list)
    markets: list[str] = field(default_factory=list)
    category: str = "其他"
    topic_category: str = "其他"
    score: int = 0
    scores: dict[str, Any] = field(default_factory=dict)
    priority: str = "reference"
    demoted_reason: str | None = None
    demoted_reasons: list[str] = field(default_factory=list)
    importance: int = 3
    event_key: str = ""
    is_reprint: bool = False
    is_pnl_showoff: bool = False
    verifiable_facts: list[dict[str, str]] = field(default_factory=list)
    summary: str = ""
    core_points: list[str] = field(default_factory=list)
    key_risks: str = ""
    outlook: str = ""
    deep_analysis: dict[str, str] = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    mock: bool = False
    reference_summary: str = ""
    merged_into: str | None = None
    continuation: dict[str, Any] | None = None

    def demoted_label(self) -> str:
        """返回降级原因的中文说明（无降级时返回空串）。"""
        if not self.demoted_reason:
            return ""
        return DEMOTED_REASON_LABELS.get(self.demoted_reason, self.demoted_reason)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ArticleResultV2:
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


def from_article_result(
    article: dict[str, Any],
    result: dict[str, Any] | None,
    *,
    classify_market_fn=None,
    is_reprint_fn=None,
    is_truthy_fn=None,
    max_quote_chars: int = 40,
    max_verifiable_facts: int = 5,
    reference_summary_max_chars: int = 40,
) -> ArticleResultV2:
    """将 `(article, analyzer_result)` 转换为标准化的 `ArticleResultV2`。"""
    result = result or {}
    analysis = result.get("analysis") or {}
    scores = dict(result.get("scores") or {})

    uid = str(article.get("user_id") or article.get("uid") or "").strip()
    article_id = str(article.get("article_id") or article.get("id") or "").strip()
    composite_id = f"{uid}_{article_id}" if uid and article_id else (article_id or uid)

    url = article.get("url") or (
        f"https://xueqiu.com/{uid}/{article_id}" if uid and article_id else ""
    )
    author = (article.get("author") or "未知").strip()
    title = (article.get("title") or "无标题").strip()
    raw_title = article.get("raw_title")
    publish_ts = article.get("publish_ts") or None
    publish_time_raw = str(
        article.get("publish_time_raw") or article.get("publish_time") or ""
    ).strip()
    content = article.get("content") or ""
    word_count = int(
        article.get("content_chars") or article.get("word_count") or len(content)
    )
    truncated = bool(result.get("truncated", article.get("truncated", False)))
    truncated_at = result.get("truncated_at", article.get("truncated_at"))
    truncated_limit = int(truncated_at or article.get("truncated_limit") or 16000)
    analyzed_content_chars = int(
        result.get("analyzed_content_chars")
        or (min(word_count, truncated_limit) if truncated else word_count)
    )
    content_source = str(article.get("content_source") or "full")

    quality_passed = bool(result.get("quality_passed", True))
    issues = list(result.get("issues") or [])

    stocks = [
        str(s).strip() for s in (analysis.get("related_stocks") or []) if str(s).strip()
    ]
    markets: list[str] = []
    if classify_market_fn is not None:
        seen_m: set[str] = set()
        for s in stocks:
            m = classify_market_fn(s)
            if m != "其他" and m not in seen_m:
                seen_m.add(m)
                markets.append(m)

    category = str(analysis.get("category") or "其他").strip() or "其他"
    topic_category = str(analysis.get("topic_category") or "其他").strip() or "其他"

    try:
        score = int(scores.get("total") or 0)
    except (TypeError, ValueError):
        score = 0

    priority = str(result.get("priority") or "reference")
    demoted_reason = result.get("demoted_reason") or result.get("demoted") or None
    demoted_reasons = [demoted_reason] if demoted_reason else []

    raw_imp = analysis.get("importance")
    try:
        importance = max(1, min(5, int(raw_imp)))
    except (TypeError, ValueError):
        importance = 3

    raw_ek = analysis.get("event_key")
    event_key = raw_ek.strip() if isinstance(raw_ek, str) else ""
    if event_key.lower() in {"none", "null", "n/a", "无"}:
        event_key = ""

    is_reprint = bool(is_reprint_fn(article)) if is_reprint_fn else False
    is_pnl_showoff = (
        bool(is_truthy_fn(analysis.get("is_pnl_showoff")))
        if is_truthy_fn
        else bool(analysis.get("is_pnl_showoff"))
    )

    verifiable_facts = normalize_verifiable_facts(
        analysis.get("verifiable_facts"),
        max_items=max_verifiable_facts,
        max_quote_chars=max_quote_chars,
    )

    summary = str(analysis.get("summary") or "").strip()
    core_points = [
        str(p).strip() for p in (analysis.get("core_points") or []) if str(p).strip()
    ]
    raw_deep = (
        analysis.get("deep_analysis")
        if isinstance(analysis.get("deep_analysis"), dict)
        else {}
    )
    pruned_deep = prune_deep_analysis_by_category(raw_deep, category)
    key_risks = str(
        analysis.get("key_risks") or raw_deep.get("key_risks") or ""
    ).strip()
    outlook = str(analysis.get("outlook") or raw_deep.get("outlook") or "").strip()

    tokens_in = int(result.get("tokens_in") or 0)
    tokens_out = int(result.get("tokens_out") or 0)
    latency_ms = int(result.get("latency_ms") or 0)
    is_mock = bool(result.get("mock", False))

    ref_summary = ""
    if quality_passed and summary:
        ref_summary = (
            summary[:reference_summary_max_chars]
            if len(summary) <= reference_summary_max_chars
            else summary[: reference_summary_max_chars - 1] + "…"
        )

    return ArticleResultV2(
        id=composite_id,
        uid=uid,
        article_id=article_id,
        author=author,
        title=title,
        raw_title=str(raw_title) if raw_title is not None else None,
        url=url,
        publish_ts=str(publish_ts) if publish_ts else None,
        publish_time_raw=publish_time_raw,
        word_count=word_count,
        content_chars=word_count,
        analyzed_content_chars=analyzed_content_chars,
        truncated=truncated,
        truncated_at=truncated_at,
        truncated_limit=truncated_limit,
        content_source=content_source,
        quality_passed=quality_passed,
        issues=issues,
        stocks=stocks,
        markets=markets,
        category=category,
        topic_category=topic_category,
        score=score,
        scores=scores,
        priority=priority,
        demoted_reason=demoted_reason,
        demoted_reasons=demoted_reasons,
        importance=importance,
        event_key=event_key,
        is_reprint=is_reprint,
        is_pnl_showoff=is_pnl_showoff,
        verifiable_facts=verifiable_facts,
        summary=summary,
        core_points=core_points,
        key_risks=key_risks,
        outlook=outlook,
        deep_analysis=pruned_deep,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        latency_ms=latency_ms,
        mock=is_mock,
        reference_summary=ref_summary,
    )
