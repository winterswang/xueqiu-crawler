"""价值投资日报 V2.0 Markdown 渲染器（T2-4 + T1-6）.

职责：
- 按接口冻结定稿 v2.0 渲染 V2 日报 Markdown（严格守卫契约 C-1…C-10）；
- 构建覆盖与缺片首屏声明（T1-6，兼容新旧 crawl_stats 与 accounts.yaml）；
- 支持正常模式、薄日模式（有效文章 ≤3 篇）、无新增模式（0 篇）；
- 构建 `{date}.json` sidecar 数据结构（供 `push_feishu`、`render_html`、`check_daily_health --quality` 消费）；
- 兼容 `ArticleResultV2` dataclass / 对象 与 `dict` 两种形态，不强依赖尚未落地的兄弟模块。
"""

from __future__ import annotations

import dataclasses
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

# ── 可选导入兄弟模块（W-A schema / dedupe，W-C sla_guard / time_utils）────

_DEFAULT_DEMOTED_REASON_LABELS: dict[str, str] = {
    "reprint": "转载/汇编，封顶「值得关注」",
    "pnl_showoff": "晒收益/账户流水，已降到参考",
    "account_quota": "同账号限额（每日必读≤1），降至「值得关注」",
    "no_verifiable_data": "无硬数据（verifiable_facts 为空），降至「值得关注」",
    "event_merged": "同事件合并",
    "same_event_merged": "同事件合并",
    "short_post": "正文过短",
    "analysis_timeout": "分析超时（SLA 守卫），降至参考",
    "llm_failed": "LLM 分析失败，降至参考",
}

try:  # pragma: no cover - W-A 落地后自动合并其共享常量
    from report_v2.schema import DEMOTED_REASON_LABELS as _SCHEMA_DEMOTED_LABELS
except Exception:
    try:  # pragma: no cover
        from scripts.report_v2.schema import (
            DEMOTED_REASON_LABELS as _SCHEMA_DEMOTED_LABELS,
        )
    except Exception:
        _SCHEMA_DEMOTED_LABELS = None

DEMOTED_REASON_LABELS: dict[str, str] = dict(_DEFAULT_DEMOTED_REASON_LABELS)
if isinstance(_SCHEMA_DEMOTED_LABELS, Mapping):
    DEMOTED_REASON_LABELS.update(_SCHEMA_DEMOTED_LABELS)

# V2.1 C 指标口径：必需 / 冗余元信息行前缀与整行模式（单一来源在 dedupe.py）
try:  # pragma: no cover
    from report_v2.dedupe import (
        META_ANALYSIS_HEADER_RE,
        META_REQUIRED_PREFIXES,
        META_REDUNDANT_PREFIXES,
        META_SUMMARY_LINE_RE,
    )
except Exception:  # pragma: no cover
    try:
        from scripts.report_v2.dedupe import (
            META_ANALYSIS_HEADER_RE,
            META_REQUIRED_PREFIXES,
            META_REDUNDANT_PREFIXES,
            META_SUMMARY_LINE_RE,
        )
    except Exception:
        META_REQUIRED_PREFIXES = ()
        META_REDUNDANT_PREFIXES = ()
        META_ANALYSIS_HEADER_RE = r"^\*\*[^\n*]+分析[：:]\*\*\s*$"
        META_SUMMARY_LINE_RE = r"^\*\*总结\*\*[：:]"

# ── 常量 ────────────────────────────────────────────────────────────────

WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

TOPIC_EMOJI: dict[str, str] = {
    "科技/AI/互联网": "🚀",
    "新能源/制造业": "🏭",
    "医药/医疗": "🏥",
    "消费/零售": "🛒",
    "金融/地产/宏观": "🏦",
    "海外市场": "🌏",
    "IPO/新股": "📝",
    "市场策略/投资理念": "📊",
    "商业航天": "🛰️",
    "其他": "📌",
}

# 按 category 裁剪深度评价维度（key_risks 与 outlook 顶层独立渲染，严禁在此重复）
CATEGORY_DEEP_DIMENSIONS: dict[str, list[tuple[tuple[str, ...], str]]] = {
    "公司研究": [
        (("business_quality",), "📍 商业模式"),
        (("management",), "👔 管理层"),
        (("competitive_position",), "🏔️ 竞争格局"),
    ],
    "行业分析": [
        (("industry_logic", "business_quality"), "🧭 行业逻辑"),
        (("competitive_position",), "🏔️ 竞争格局"),
    ],
    "宏观经济": [
        (("macro_logic", "core_logic", "business_quality"), "🌐 核心逻辑"),
    ],
    "投资理念": [
        (("core_method", "business_quality"), "💡 核心方法"),
        (("investor_takeaway",), "🎯 对投资者的启示"),
    ],
    "其他": [
        (
            ("business_quality", "industry_logic", "macro_logic", "core_method"),
            "📍 核心逻辑",
        ),
        (("competitive_position",), "🏔️ 竞争格局"),
        (("investor_takeaway",), "🎯 启示"),
    ],
}

# 兜底识别未涉及/模板空转段落（即使上游漏过也不渲染）
_EMPTY_DIM_PATTERNS = (
    "本文未涉及",
    "文章未涉及",
    "文中未涉及",
    "未直接评价",
    "未涉及具体公司",
    "本文并非公司研究",
    "本文为行业深度",
    "本文为投资理念",
    "本文为宏观",
    "摘要未提供",
    "无法对管理层直接定级",
    "无法判断管理层",
    "无相关信息",
    "LLM 返回不完整",
    "[部分解析]",
)

# 原始 HTML 标签匹配（C-10 守卫：标准 Markdown 不得含原始 HTML 标签）
_RAW_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*?)?/?>")

# 句界标点
_SENT_END = "。！？；!?;"
_SENT_SOFT = "，,、：:"

# 股票市场括号代码解析（兜底，若 analyzer/shared 未传入 markets 时使用）
_PAREN_CODE_RE = re.compile(r"[（(]([A-Za-z0-9.\-_]+)[)）]")
_US_TICKER_RE = re.compile(r"^[A-Z][A-Z.\-]{0,5}$")
_A_SHARE_RE = re.compile(r"^(?:SH|SZ|BJ)?\d{6}(?:\.(?:SH|SZ|BJ))?$", re.IGNORECASE)
_HK_SHARE_RE = re.compile(r"^(?:HK)?\d{4,5}(?:\.HK)?$", re.IGNORECASE)
_JP_SHARE_RE = re.compile(r"^\d{4,5}\.T$", re.IGNORECASE)

# 用于 C-4 链接纯净度：剥离正文中可能混入的非本篇 xueqiu 文章链接
_XUEQIU_ARTICLE_LINK_RE = re.compile(r"https?://xueqiu\.com/(\d+)/(\d+)")


# ── 对象 / dict 统一兼容 helper ─────────────────────────────────────────


def _to_dict(item: Any) -> dict[str, Any]:
    """将 ArticleResultV2 对象 / dataclass / dict 统一转为 dict."""
    if item is None:
        return {}
    if isinstance(item, dict):
        return dict(item)
    to_dict_fn = getattr(item, "to_dict", None)
    if callable(to_dict_fn):
        res = to_dict_fn()
        if isinstance(res, dict):
            return dict(res)
    if dataclasses.is_dataclass(item):
        return dataclasses.asdict(item)
    return dict(vars(item))


def _normalize_article(raw: Any) -> dict[str, Any]:
    """规范化单篇 ArticleResultV2，补全兼容别名与默认值."""
    d = _to_dict(raw)
    uid = str(d.get("uid") or d.get("user_id") or "")
    article_id = str(d.get("article_id") or d.get("post_id") or "")
    aid = str(
        d.get("id") or (f"{uid}_{article_id}" if uid and article_id else article_id)
    )
    url = str(
        d.get("url")
        or (f"https://xueqiu.com/{uid}/{article_id}" if uid and article_id else "")
    )

    scores = d.get("scores") if isinstance(d.get("scores"), Mapping) else {}
    raw_score = d.get("score")
    if raw_score is None:
        raw_score = scores.get("total", 0)
    try:
        score = int(raw_score or 0)
    except (TypeError, ValueError):
        score = 0

    try:
        importance = int(d.get("importance") or 3)
    except (TypeError, ValueError):
        importance = 3
    importance = max(1, min(5, importance))

    stocks_raw = d.get("stocks")
    if stocks_raw is None:
        stocks_raw = d.get("related_stocks")
    stocks = [str(s).strip() for s in (stocks_raw or []) if str(s).strip()]

    deep = d.get("deep_analysis")
    deep_dict = dict(deep) if isinstance(deep, Mapping) else {}

    key_risks = str(d.get("key_risks") or deep_dict.get("key_risks") or "").strip()
    outlook = str(d.get("outlook") or deep_dict.get("outlook") or "").strip()

    facts_in = d.get("verifiable_facts") or []
    facts: list[dict[str, str]] = []
    for f in facts_in:
        fd = _to_dict(f) if not isinstance(f, str) else {"fact": f}
        fact_text = str(fd.get("fact") or "").strip()
        val_text = str(fd.get("value") or "").strip()
        unit_text = str(fd.get("unit") or "").strip()
        quote_text = str(fd.get("quote") or "").strip()
        if fact_text or val_text:
            facts.append(
                {
                    "fact": fact_text,
                    "value": val_text,
                    "unit": unit_text,
                    "quote": quote_text[:40],
                }
            )

    demoted_reason = d.get("demoted_reason")
    if demoted_reason is None:
        demoted_reason = d.get("demoted")
    demoted_reasons = list(d.get("demoted_reasons") or [])
    if demoted_reason and demoted_reason not in demoted_reasons:
        demoted_reasons.append(str(demoted_reason))

    content_chars = d.get("content_chars")
    if content_chars is None:
        content_chars = d.get("word_count")
    if content_chars is None:
        content_chars = len(str(d.get("content") or ""))
    try:
        content_chars = int(content_chars)
    except (TypeError, ValueError):
        content_chars = 0

    truncated_limit = int(d.get("truncated_limit") or d.get("truncated_at") or 16000)
    truncated = (
        bool(d.get("truncated"))
        if "truncated" in d
        else (content_chars > truncated_limit)
    )

    markets = d.get("markets")
    if markets is None:
        markets = _infer_markets_from_stocks(stocks)
    else:
        markets = [
            str(m).strip()
            for m in markets
            if str(m).strip() and str(m).strip() != "其他"
        ]

    quality_passed = bool(d.get("quality_passed", True))
    priority = str(d.get("priority") or "reference")
    if priority not in ("must_read", "worth_reading", "market_news", "reference"):
        priority = "reference"

    return {
        "id": aid,
        "uid": uid,
        "article_id": article_id,
        "author": str(d.get("author") or "匿名").strip(),
        "title": _strip_raw_html(str(d.get("title") or "无标题")).strip() or "无标题",
        "raw_title": d.get("raw_title"),
        "url": url,
        "publish_ts": d.get("publish_ts"),
        "publish_time_raw": str(
            d.get("publish_time_raw") or d.get("publish_time") or ""
        ).strip(),
        "content_chars": content_chars,
        "truncated": truncated,
        "truncated_limit": truncated_limit,
        "content_source": str(d.get("content_source") or "full"),
        "quality_passed": quality_passed,
        "issues": [str(x).strip() for x in (d.get("issues") or []) if str(x).strip()],
        "stocks": stocks,
        "markets": markets,
        "category": str(d.get("category") or "其他").strip(),
        "topic_category": str(d.get("topic_category") or "其他").strip(),
        "score": score,
        "scores": dict(scores) if scores else {"total": score},
        "priority": priority,
        "demoted_reason": str(demoted_reason) if demoted_reason else None,
        "demoted_reasons": demoted_reasons,
        "importance": importance,
        "event_key": str(d.get("event_key") or "").strip(),
        "is_reprint": bool(d.get("is_reprint", demoted_reason == "reprint")),
        "verifiable_facts": facts,
        "summary": _strip_raw_html(str(d.get("summary") or "")).strip(),
        "reference_summary": _strip_raw_html(
            str(d.get("reference_summary") or "")
        ).strip(),
        "merged_into": str(d.get("merged_into") or "").strip() or None,
        "core_points": [
            _strip_raw_html(str(p)).strip()
            for p in (d.get("core_points") or [])
            if str(p).strip()
        ],
        "key_risks": _strip_raw_html(key_risks),
        "outlook": _strip_raw_html(outlook),
        "deep_analysis": {
            str(k): _strip_raw_html(str(v)).strip()
            for k, v in deep_dict.items()
            if v is not None and str(v).strip()
        },
        "tokens_in": int(d.get("tokens_in") or 0),
        "tokens_out": int(d.get("tokens_out") or 0),
        "latency_ms": int(d.get("latency_ms") or 0),
        "mock": bool(d.get("mock", False)),
        "continuation": d.get("continuation"),
    }


# ── 文本清洗与排版工具 ──────────────────────────────────────────────────


def _strip_raw_html(text: str) -> str:
    """移除原始 HTML 标签，确保产出纯标准 Markdown（C-10）."""
    if not text:
        return ""
    return _RAW_HTML_TAG_RE.sub("", text)


def _sanitize_xueqiu_links_in_body(text: str, own_uid: str, own_aid: str) -> str:
    """守卫 C-4：正文内容里不得混入指向其他雪球文章的裸链接."""
    if not text:
        return ""

    def _repl(match: re.Match[str]) -> str:
        uid, aid = match.group(1), match.group(2)
        if uid == own_uid and aid == own_aid:
            return match.group(0)
        return f"雪球帖({uid}/{aid})"

    return _XUEQIU_ARTICLE_LINK_RE.sub(_repl, text)


def clip_sentence(text: str, limit: int = 80) -> str:
    """按句末或逗号边界截断，避免从词中间劈开."""
    t = (text or "").strip()
    if len(t) <= limit:
        return t
    head = t[:limit]
    cut = max(head.rfind(c) for c in _SENT_END)
    if cut >= limit * 0.5:
        return t[: cut + 1]
    cut = max(head.rfind(c) for c in _SENT_SOFT)
    if cut >= limit * 0.5:
        return t[:cut] + "…"
    return head + "…"


def split_long_paragraph(text: str, max_len: int = 220) -> list[str]:
    """LN-2 纯排版长段拆分：>max_len 字按句末标点拆为多段，不改写文字."""
    t = (text or "").strip()
    if not t:
        return []
    # 先保留原文已有换行分段
    raw_paras = [p.strip() for p in re.split(r"\n{2,}", t) if p.strip()]
    result: list[str] = []
    for para in raw_paras:
        if len(para) <= max_len:
            result.append(para)
            continue
        # 按中文/英文句末标点切句
        sentences = re.findall(r"[^。！？；!?;\n]+[。！？；!?;]?", para)
        sentences = [s.strip() for s in sentences if s.strip()]
        if len(sentences) <= 1:
            result.append(para)
            continue
        buf = ""
        for sent in sentences:
            if buf and len(buf) + len(sent) > max_len:
                result.append(buf)
                buf = sent
            else:
                buf = f"{buf}{sent}" if buf else sent
        if buf:
            result.append(buf)
    return result


def _is_empty_dim_text(text: str) -> bool:
    """判断维度文本是否为空转/未涉及模板句."""
    t = (text or "").strip()
    if not t:
        return True
    return any(pat in t for pat in _EMPTY_DIM_PATTERNS)


def _classify_stock_market_fallback(stock: str) -> str:
    """解析 `公司名(代码)` 或纯代码所属市场（兜底实现，对齐 T1-2 口径）."""
    s = (stock or "").strip()
    if not s:
        return "其他"
    m = _PAREN_CODE_RE.search(s)
    code = m.group(1).strip() if m else s
    up = code.upper()
    if ".HK" in up or "港股" in s or (code.isdigit() and len(code) == 5):
        return "港股"
    if _JP_SHARE_RE.match(up) or "日股" in s:
        return "日股"
    if _A_SHARE_RE.match(up) or "A股" in s:
        return "A股"
    if _US_TICKER_RE.match(up):
        return "美股"
    if _HK_SHARE_RE.match(up) and ".HK" in up:
        return "港股"
    return "其他"


def _infer_markets_from_stocks(stocks: Sequence[str]) -> list[str]:
    seen: list[str] = []
    for stock in stocks:
        market = _classify_stock_market_fallback(stock)
        if market != "其他" and market not in seen:
            seen.append(market)
    return seen


def _format_publish_display(publish_ts: str | None, publish_time_raw: str) -> str:
    """格式化发布时间显示（优先调用 W-C time_utils，否则本地 ISO 格式化）."""
    try:
        from time_utils import format_publish_display as _wc_fmt  # type: ignore

        return _wc_fmt(publish_ts, publish_time_raw)
    except Exception:
        pass
    if publish_ts:
        try:
            dt = datetime.fromisoformat(str(publish_ts).replace("Z", "+00:00"))
            return dt.strftime("%m-%d %H:%M")
        except ValueError:
            pass
    return publish_time_raw or "未知"


def _format_truncation_notice(content_chars: int, truncated_limit: int) -> str:
    """格式化长文截断标注（优先调用 W-C sla_guard，否则本地一致格式）."""
    try:
        from sla_guard import format_truncation_notice as _wc_trunc  # type: ignore

        return _wc_trunc(content_chars, truncated_limit)
    except Exception:
        pass
    return f"原文 {content_chars:,} 字，分析基于前 {truncated_limit:,} 字"


def _format_demoted_reason(reason: str | None) -> str:
    if not reason:
        return ""
    return DEMOTED_REASON_LABELS.get(reason, reason)


# ── 覆盖与缺片声明（T1-6） ──────────────────────────────────────────────


def load_accounts_summary(accounts_path: str | Path | None = None) -> dict[str, Any]:
    """从 config/accounts.yaml 统计启用/停用账号数（只读，失败优雅降级）."""
    path = (
        Path(accounts_path)
        if accounts_path
        else (
            Path(__file__).resolve().parent.parent.parent / "config" / "accounts.yaml"
        )
    )
    if not path.exists():
        return {
            "enabled_accounts": 0,
            "disabled_accounts": 0,
            "disabled_account_names": [],
        }
    try:
        import yaml

        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return {
            "enabled_accounts": 0,
            "disabled_accounts": 0,
            "disabled_account_names": [],
        }

    accounts = data.get("accounts") or []
    enabled = [a for a in accounts if a.get("enabled", True)]
    disabled = [a for a in accounts if not a.get("enabled", True)]
    return {
        "enabled_accounts": len(enabled),
        "disabled_accounts": len(disabled),
        "disabled_account_names": [
            str(a.get("name") or a.get("id") or "") for a in disabled
        ],
    }


def build_coverage_info(
    *,
    crawl_stats: Mapping[str, Any] | None = None,
    accounts_info: Mapping[str, Any] | None = None,
    analysis_timed_out: int = 0,
) -> dict[str, Any]:
    """统一构建 coverage dict（对齐 {date}.json §2.1 schema 与 T1-6 缺片判定）."""
    cs = dict(crawl_stats or {})
    acc = dict(accounts_info or {})

    enabled_accounts = int(
        acc.get("enabled_accounts")
        or cs.get("enabled_accounts")
        or cs.get("total_users")
        or 0
    )
    disabled_accounts = int(
        acc.get("disabled_accounts") or cs.get("disabled_accounts") or 0
    )
    disabled_names = list(
        acc.get("disabled_account_names") or cs.get("disabled_account_names") or []
    )

    total_users = int(cs.get("total_users") or enabled_accounts)
    # 兼容历史 crawl_stats（例如停用 2 账号前采集的 19/19 回放）：展示分母不小于实采总数
    display_enabled = (
        total_users
        if (
            cs
            and total_users > 0
            and enabled_accounts > 0
            and total_users != enabled_accounts
        )
        else (enabled_accounts or total_users)
    )
    successful = int(cs.get("successful", total_users if cs else enabled_accounts))
    failed = int(cs.get("failed", 0))
    blocked_articles = int(cs.get("blocked_articles", 0))
    failed_accounts = list(cs.get("failed_accounts") or [])

    with_updates = cs.get("with_updates")
    no_updates = cs.get("no_updates")
    duplicate_only = cs.get("duplicate_only")

    gap_parts: list[str] = []
    if failed > 0:
        names = (
            f"（{'、'.join(str(x) for x in failed_accounts[:5])}）"
            if failed_accounts
            else ""
        )
        gap_parts.append(f"爬取失败账号 {failed} 个{names}")
    if blocked_articles > 0:
        gap_parts.append(f"风控拦截 {blocked_articles} 篇")
    if display_enabled > 0 and cs and successful + failed < display_enabled:
        missing = display_enabled - successful - failed
        gap_parts.append(f"未覆盖启用账号 {missing} 个")
    if analysis_timed_out > 0:
        gap_parts.append(f"分析超时 {analysis_timed_out} 篇（已降参考）")

    has_gap = bool(gap_parts)
    gap_summary = "；".join(gap_parts)

    return {
        "enabled_accounts": display_enabled,
        "configured_enabled_accounts": enabled_accounts,
        "disabled_accounts": disabled_accounts,
        "disabled_account_names": disabled_names,
        "total_users": total_users,
        "successful": successful,
        "with_updates": int(with_updates) if with_updates is not None else None,
        "no_updates": int(no_updates) if no_updates is not None else None,
        "duplicate_only": int(duplicate_only) if duplicate_only is not None else None,
        "failed": failed,
        "failed_accounts": [str(x) for x in failed_accounts],
        "blocked_articles": blocked_articles,
        "analysis_timed_out": int(analysis_timed_out),
        "has_gap": has_gap,
        "gap_summary": gap_summary,
    }


def _format_coverage_banner(
    coverage: Mapping[str, Any],
    counts: Mapping[str, int],
    data_cutoff: str,
) -> list[str]:
    """渲染报告首屏覆盖声明与缺片行（T1-6）."""
    enabled = coverage.get("enabled_accounts") or coverage.get("total_users") or 0
    successful = coverage.get("successful", 0)
    failed = coverage.get("failed", 0)
    disabled = coverage.get("disabled_accounts", 0)
    with_updates = coverage.get("with_updates")
    no_updates = coverage.get("no_updates")
    duplicate_only = coverage.get("duplicate_only")

    if enabled > 0:
        if with_updates is not None and no_updates is not None:
            dup_seg = f" / 重复 {duplicate_only}" if duplicate_only is not None else ""
            acct_part = (
                f"启用账号 {successful}/{enabled} 有结果"
                f"（有更新 {with_updates} / 无更新 {no_updates}{dup_seg} / 失败 {failed}）"
            )
        else:
            acct_part = f"启用账号 {successful}/{enabled} 有结果（失败 {failed}）"
        if disabled > 0:
            acct_part += f" · 停用保留 {disabled}"
    else:
        acct_part = "账号统计未提供"

    lines = [
        (
            f"> **覆盖声明**：{acct_part}"
            f" · 新增 {counts['total']} 篇 · 有效 {counts['passed']}"
            f" · 必读 {counts['must_read']} · 值得关注 {counts['worth_reading']}"
            f" · 参考 {counts['reference']} · 数据截至 {data_cutoff}"
        )
    ]

    if coverage.get("has_gap"):
        lines.append(
            f"> ⚠️ **缺片声明**：{coverage.get('gap_summary') or '存在采集或分析缺片'}"
        )

    return lines


# ── 事件分组与排序 helper ───────────────────────────────────────────────


def _priority_sort_key(art: Mapping[str, Any]) -> tuple[int, int, int, str]:
    return (
        -int(art.get("score") or 0),
        -int(art.get("importance") or 3),
        -len(art.get("verifiable_facts") or []),
        str(art.get("id") or ""),
    )


def _build_worth_reading_event_groups(
    worth_articles: Sequence[dict[str, Any]],
    provided_groups: Sequence[Mapping[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], set[str]]:
    """构造值得关注段的事件分组（优先复用 W-A dedupe.py 产物，否则按 event_key 兜底）.

    返回:
        groups: [{event_key, topic_category, primary: dict, children: list[dict], total_score: int}]
        child_ids: 被合并为附属篇的 article id 集合（速览不重复输出其 summary）
    """
    by_id = {a["id"]: a for a in worth_articles}
    used_ids: set[str] = set()
    groups: list[dict[str, Any]] = []
    child_ids: set[str] = set()

    if provided_groups:
        for g in provided_groups:
            ek = str(g.get("event_key") or "").strip()
            raw_ids: list[str] = []
            if g.get("article_ids"):
                raw_ids = [str(x) for x in g.get("article_ids", [])]
            else:
                if g.get("primary_id"):
                    raw_ids.append(str(g["primary_id"]))
                raw_ids.extend(str(x) for x in (g.get("merged_ids") or []))
            aids = [i for i in raw_ids if i in by_id and i not in used_ids]
            if not aids:
                continue
            members = sorted([by_id[i] for i in aids], key=_priority_sort_key)
            # 若明确给了 primary_id 且在成员中，尊重该 primary
            p_id = str(g.get("primary_id") or "")
            if p_id and p_id in by_id and p_id in aids:
                primary = by_id[p_id]
                children = [m for m in members if m["id"] != p_id]
            else:
                primary = members[0]
                children = members[1:]
            for m in members:
                used_ids.add(m["id"])
            for c in children:
                child_ids.add(c["id"])
            groups.append(
                {
                    "event_key": ek,
                    "topic_category": primary.get("topic_category") or "其他",
                    "primary": primary,
                    "children": children,
                    "total_score": sum(m["score"] for m in members),
                }
            )

    # 剩余未被 provided_groups 覆盖的文章：按非空 event_key 自动合并（DD-5 兜底）
    remaining = [a for a in worth_articles if a["id"] not in used_ids]
    by_ek: dict[str, list[dict[str, Any]]] = {}
    singles: list[dict[str, Any]] = []
    for a in remaining:
        ek = a.get("event_key") or ""
        if ek:
            by_ek.setdefault(ek, []).append(a)
        else:
            singles.append(a)

    for ek, members in by_ek.items():
        members_sorted = sorted(members, key=_priority_sort_key)
        primary = members_sorted[0]
        children = members_sorted[1:]
        for c in children:
            child_ids.add(c["id"])
        groups.append(
            {
                "event_key": ek,
                "topic_category": primary.get("topic_category") or "其他",
                "primary": primary,
                "children": children,
                "total_score": sum(m["score"] for m in members_sorted),
            }
        )

    for a in singles:
        groups.append(
            {
                "event_key": "",
                "topic_category": a.get("topic_category") or "其他",
                "primary": a,
                "children": [],
                "total_score": a["score"],
            }
        )

    return groups, child_ids


# ── 单篇渲染（必读 / 值得关注 / 薄日 / 市场资讯 / 参考） ──────────────────


def _format_verifiable_fact_item(f: Mapping[str, str]) -> str:
    fact = f.get("fact", "").strip()
    val = f.get("value", "").strip()
    unit = f.get("unit", "").strip()
    quote = f.get("quote", "").strip()

    # 避免 "5%-10%" + "%" → "5%-10%%" 与 fact 已含 value 时的重复拼接
    val_with_unit = val
    if unit and val and not val.endswith(unit):
        val_with_unit = f"{val}{unit}"
    elif unit and not val:
        val_with_unit = unit

    if (
        fact
        and val_with_unit
        and val_with_unit not in fact
        and (not val or val not in fact)
    ):
        head = f"{fact}：{val_with_unit}"
    else:
        head = fact or val_with_unit
    if not head:
        return ""
    if quote:
        return f"{head}（原文：「{quote[:40]}」）"
    return head


def _format_verifiable_facts(facts: Sequence[Mapping[str, str]]) -> str:
    parts = [s for f in facts[:5] if (s := _format_verifiable_fact_item(f))]
    return "；".join(parts)


def _render_continuation_line(cont: Mapping[str, Any]) -> str:
    """渲染 V2.1 跨日主线「续」行（仅详写文章、仅 `prev_count_7d >= 1` 时调用）。"""
    prev_date = str(cont.get("prev_date") or "").strip()
    prev_count = int(cont.get("prev_count_7d") or 0)
    prev_summary = clip_sentence(str(cont.get("prev_summary") or "").strip(), 40)
    prev_url = str(cont.get("prev_url") or "").strip()
    parts = [f"上次 {prev_date}（近 7 日第 {prev_count} 次）"]
    if prev_summary:
        parts.append(f"上次结论：{prev_summary}")
    if prev_url:
        parts.append(f"[上次原文]({prev_url})")
    return "- **续**：" + " · ".join(parts)


def _render_article_full(
    index: int,
    article: dict[str, Any],
    *,
    children: Sequence[dict[str, Any]] = (),
    event_key: str = "",
) -> list[str]:
    """渲染详写文章块（必读 / 值得关注），严格遵循 DD-1/DD-3/C-4/C-7/C-10."""
    uid = article["uid"]
    aid = article["article_id"]
    lines: list[str] = [f"#### {index}. {article['title']}", ""]

    pub_display = _format_publish_display(
        article["publish_ts"], article["publish_time_raw"]
    )
    lines.append(
        f"- **作者**：{article['author']} · **发布**：{pub_display} · **链接**：{article['url']}"
    )

    if article["stocks"]:
        stock_str = ", ".join(article["stocks"])
        market_str = (
            f"（市场：{'、'.join(article['markets'])}）" if article["markets"] else ""
        )
        lines.append(f"- **相关股票**：{stock_str}{market_str}")

    # V2.1 D 跨日主线轻量：仅详写文章在「相关股票」行后渲染「续」行（零 LLM）
    cont = article.get("continuation")
    if cont and int(cont.get("prev_count_7d") or 0) >= 1:
        lines.append(_render_continuation_line(cont))

    if article["truncated"]:
        lines.append(
            f"- **长文截断**：{_format_truncation_notice(article['content_chars'], article['truncated_limit'])}"
        )
    elif article["content_source"] == "excerpt":
        lines.append("- **来源说明**：首页摘要（未取到全文）")

    if article["demoted_reason"]:
        lines.append(f"- **降级**：{_format_demoted_reason(article['demoted_reason'])}")

    if article["verifiable_facts"]:
        fact_items = [
            _sanitize_xueqiu_links_in_body(s, uid, aid)
            for f in article["verifiable_facts"][:5]
            if (s := _format_verifiable_fact_item(f))
        ]
        if fact_items:
            lines.append("")
            lines.append("**可核数据：**")
            for item_str in fact_items:
                lines.append(f"- {item_str}")

    if article["core_points"]:
        lines.append("")
        lines.append("**核心观点：**")
        for idx, pt in enumerate(article["core_points"][:5], 1):
            clean_pt = _sanitize_xueqiu_links_in_body(pt, uid, aid)
            # 2 空格缩进（兼容 V1 且防止 push_feishu._section_items 把观点误判为文章标题）
            lines.append(f"  {idx}. {clean_pt}")

    if article["key_risks"] and not _is_empty_dim_text(article["key_risks"]):
        lines.append("")
        lines.append("**关键风险：**")
        clean_risks = _sanitize_xueqiu_links_in_body(article["key_risks"], uid, aid)
        for para in split_long_paragraph(clean_risks, 220):
            lines.append(para)

    if article["outlook"] and not _is_empty_dim_text(article["outlook"]):
        lines.append("")
        lines.append("**后续关注：**")
        clean_outlook = _sanitize_xueqiu_links_in_body(article["outlook"], uid, aid)
        for para in split_long_paragraph(clean_outlook, 220):
            lines.append(para)

    # 深度评价：按 category 裁剪维度，跳过 key_risks / outlook 与空转维度
    da = article["deep_analysis"]
    dims_spec = CATEGORY_DEEP_DIMENSIONS.get(
        article["category"], CATEGORY_DEEP_DIMENSIONS["其他"]
    )
    rendered_dims: list[tuple[str, list[str]]] = []
    used_keys: set[str] = {"key_risks", "outlook"}
    for key_aliases, label in dims_spec:
        val = ""
        for k in key_aliases:
            if k in used_keys:
                continue
            cand = da.get(k, "").strip()
            if cand and not _is_empty_dim_text(cand):
                val = cand
                used_keys.add(k)
                break
        if val:
            clean_val = _sanitize_xueqiu_links_in_body(val, uid, aid)
            rendered_dims.append((label, split_long_paragraph(clean_val, 220)))

    if rendered_dims:
        lines.append("")
        lines.append("**深度评价：**")
        for label, paras in rendered_dims:
            if len(paras) == 1:
                lines.append(f"- **{label}**：{paras[0]}")
            else:
                lines.append(f"- **{label}**：{paras[0]}")
                for extra in paras[1:]:
                    lines.append(f"  {extra}")

    # DD-5 同事件合并的附属篇（仅在此处输出附属篇 summary，保证 summary_occurrences=1）
    if children:
        lines.append("")
        ek_tag = f"（`{event_key}`）" if event_key else ""
        lines.append(f"**同事件合并补充{ek_tag}：**")
        for child in children:
            c_sum = child["summary"] or clip_sentence(
                child["core_points"][0] if child["core_points"] else "", 60
            )
            c_line = f"- **{child['author']}** · {child['title']}"
            if c_sum:
                c_line += f"：{c_sum}"
            c_line += f" [原文]({child['url']})"
            lines.append(c_line)

    lines.append("")
    lines.append("---")
    lines.append("")
    return lines


def _render_article_thin(index: int, article: dict[str, Any]) -> list[str]:
    """薄日模式（有效 ≤3 篇）精简详情块：保留 C-4 锚点，不展开五维深度评价，不重复 summary."""
    uid = article["uid"]
    aid = article["article_id"]
    pub_display = _format_publish_display(
        article["publish_ts"], article["publish_time_raw"]
    )
    lines: list[str] = [
        f"#### {index}. {article['title']}",
        "",
        f"- **作者**：{article['author']} · **发布**：{pub_display} · **链接**：{article['url']}",
    ]
    if article["stocks"]:
        lines.append(f"- **相关股票**：{', '.join(article['stocks'])}")
    if article["verifiable_facts"]:
        facts_str = _format_verifiable_facts(article["verifiable_facts"])
        if facts_str:
            lines.append(
                f"- **可核数据**：{_sanitize_xueqiu_links_in_body(facts_str, uid, aid)}"
            )
    if article["demoted_reason"]:
        lines.append(f"- **降级**：{_format_demoted_reason(article['demoted_reason'])}")
    if article["core_points"]:
        first_pt = _sanitize_xueqiu_links_in_body(article["core_points"][0], uid, aid)
        lines.append(f"- **核心论点**：{clip_sentence(first_pt, 120)}")
    lines.append("")
    return lines


def _render_market_news_item(index: int, article: dict[str, Any]) -> list[str]:
    """渲染市场资讯条目（保持 C-3/C-4/C-9 链接契约）."""
    pub_display = _format_publish_display(
        article["publish_ts"], article["publish_time_raw"]
    )
    lines = [
        f"#### {index}. {article['title']}",
        "",
        f"- **作者**：{article['author']} · **发布**：{pub_display} · **链接**：{article['url']}",
    ]
    if article["summary"]:
        lines.append(f"- **要点**：{article['summary']}")
    lines.append("")
    return lines


def _render_reference_item(index: int, article: dict[str, Any]) -> list[str]:
    """渲染参考段条目：有效文章 100% 渲染已有 summary 一行，无效文章标明 issues."""
    title = article["title"]
    url = article["url"]
    author = article["author"]

    if not article["quality_passed"]:
        issue_text = (
            "；".join(article["issues"]) if article["issues"] else "未通过质量检测"
        )
        return [
            f"{index}. [{title}]({url})（{author}）",
            f"   - ⚠️ {issue_text}",
        ]

    # 有效文章：优先渲染已有 summary（≤40字截断，不丢内容）
    summary = article.get("reference_summary") or article["summary"]
    demoted_label = _format_demoted_reason(article["demoted_reason"])
    if summary:
        short_sum = clip_sentence(summary, 40)
        line = f"{index}. [{title}]({url})（{author}）— {short_sum}"
        if demoted_label:
            return [line, f"   - ⚠️ {demoted_label}"]
        return [line]

    # 无 summary 的特殊场景（超时 / LLM 失败 / mock）
    note = demoted_label or (
        "；".join(article["issues"]) if article["issues"] else "暂无摘要"
    )
    return [
        f"{index}. [{title}]({url})（{author}）",
        f"   - ⚠️ {note}",
    ]


# ── 内置兜底 metrics 计算（W-A compute_report_metrics 优先） ─────────────


def _fallback_compute_metrics(
    md_text: str,
    articles: Sequence[dict[str, Any]],
    model_name: str,
    llm_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """计算全套验收 metrics，字段名与接口冻结定稿 v2.0 100% 对齐."""
    llm_stats = llm_stats or {}

    # 1. summary_occurrences（统计每篇已渲染 summary 在全文中的出现次数最大值）
    rendered_summaries = [
        a["summary"]
        for a in articles
        if a["quality_passed"]
        and a["summary"]
        and a["priority"] in ("must_read", "worth_reading", "market_news")
    ]
    summary_occ = (
        max((md_text.count(s) for s in rendered_summaries), default=1)
        if rendered_summaries
        else 1
    )

    # 2. 头部风险同源计数（检查 ### ⚠️ 风险与机会 段是否复制了任何 key_risks）
    head_risk_same = 0
    risk_sec_m = re.search(
        r"^### ⚠️ 风险与机会\s*\n(.*?)(?=^## |\Z)",
        md_text,
        re.MULTILINE | re.DOTALL,
    )
    if risk_sec_m:
        risk_body = risk_sec_m.group(1)
        for a in articles:
            kr = (a.get("key_risks") or "").strip()
            if len(kr) >= 20 and kr[:25] in risk_body:
                head_risk_same += 1

    # 3. 模型名计数
    model_name_count = md_text.count(model_name) if model_name else 0

    # 4. 标题截断率（末尾为 ... 或 … 且长度 > 40 视为疑似截断）
    total_arts = len(articles)
    title_trunc_cnt = sum(
        1
        for a in articles
        if (a["title"].endswith("...") or a["title"].endswith("…"))
        and len(a["title"]) > 40
    )
    title_trunc_ratio = round(title_trunc_cnt / total_arts, 4) if total_arts else 0.0

    # 5. 元信息行占比（V2.1 C 新口径：只统计冗余元信息行，排除必需行）
    non_empty_lines = [ln for ln in md_text.splitlines() if ln.strip()]
    required_lines = 0
    redundant_lines = 0
    for ln in non_empty_lines:
        st = ln.strip()
        if st.startswith(META_REQUIRED_PREFIXES) or st.startswith("**可核数据："):
            required_lines += 1
        elif (
            st.startswith(META_REDUNDANT_PREFIXES)
            or re.match(META_ANALYSIS_HEADER_RE, st)
            or re.match(META_SUMMARY_LINE_RE, st)
            or (model_name and model_name in st and not st.startswith("*分析模型"))
        ):
            redundant_lines += 1
    total_lines = len(non_empty_lines)
    meta_line_ratio = round(redundant_lines / total_lines, 4) if total_lines else 0.0
    meta_required_ratio = round(required_lines / total_lines, 4) if total_lines else 0.0

    # 6. 逐字重复率 & 重复长句（≥20字完全相同句）
    sentences = [
        s.strip()
        for s in re.split(r"[。！？；\n]+", md_text)
        if len(s.strip()) >= 20 and not s.strip().startswith(("#", "|", ">", "-", "*"))
    ]
    sent_counter = Counter(sentences)
    repeated_long = sum(cnt - 1 for cnt in sent_counter.values() if cnt > 1)
    dup_chars = sum(len(s) * (cnt - 1) for s, cnt in sent_counter.items() if cnt > 1)
    total_chars = max(len(md_text), 1)
    dup_char_ratio = round(dup_chars / total_chars, 4)

    # 7. 参考有效文章 summary 渲染率
    ref_valid = [
        a for a in articles if a["priority"] == "reference" and a["quality_passed"]
    ]
    ref_with_sum = [a for a in ref_valid if a["summary"]]
    ref_ratio = round(len(ref_with_sum) / len(ref_valid), 4) if ref_valid else 1.0

    # 8. 模板空转段计数
    empty_dims = sum(1 for pat in _EMPTY_DIM_PATTERNS if pat in md_text)

    # 9. 长文截断
    truncated_cnt = sum(1 for a in articles if a["truncated"])
    truncated_ratio = round(truncated_cnt / total_arts, 4) if total_arts else 0.0

    # 10. 必读作者分布
    must_authors = dict(
        Counter(a["author"] for a in articles if a["priority"] == "must_read")
    )

    tokens_in = int(llm_stats.get("tokens_in") or sum(a["tokens_in"] for a in articles))
    tokens_out = int(
        llm_stats.get("tokens_out") or sum(a["tokens_out"] for a in articles)
    )
    llm_calls = int(llm_stats.get("llm_calls") or llm_stats.get("total_calls") or 0)

    return {
        "duplicate_char_ratio": dup_char_ratio,
        "repeated_long_sentences": repeated_long,
        "summary_occurrences": summary_occ,
        "head_risk_same_source_count": head_risk_same,
        "model_name_count": model_name_count,
        "title_truncated_count": title_trunc_cnt,
        "title_truncated_ratio": title_trunc_ratio,
        "meta_line_ratio": meta_line_ratio,
        "meta_required_ratio": meta_required_ratio,
        "reference_valid_count": len(ref_valid),
        "reference_summary_rendered_count": len(ref_with_sum),
        "reference_summary_render_ratio": ref_ratio,
        "template_empty_dims": empty_dims,
        "truncated_articles": truncated_cnt,
        "truncated_article_ratio": truncated_ratio,
        "must_read_authors": must_authors,
        "llm_calls": llm_calls,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_in + tokens_out,
    }


def _compute_metrics(
    md_text: str,
    articles: Sequence[dict[str, Any]],
    model_name: str,
    llm_stats: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """优先调用 W-A dedupe.compute_report_metrics，并用兜底补齐兼容键."""
    fallback = _fallback_compute_metrics(md_text, articles, model_name, llm_stats)
    try:
        from report_v2.dedupe import compute_report_metrics  # type: ignore
        from report_v2.schema import ArticleResultV2  # type: ignore

        ar_objs = [
            ArticleResultV2.from_dict(
                {
                    **a,
                    "word_count": a.get("content_chars", 0),
                    "truncated_at": a.get("truncated_limit", 16000),
                }
            )
            for a in articles
        ]
        # 兼容 llm_stats 两种键名：total_calls/llm_calls, input_tokens/tokens_in
        stats_for_wa = dict(llm_stats or {})
        if "total_calls" not in stats_for_wa and "llm_calls" in stats_for_wa:
            stats_for_wa["total_calls"] = stats_for_wa["llm_calls"]
        if "input_tokens" not in stats_for_wa and "tokens_in" in stats_for_wa:
            stats_for_wa["input_tokens"] = stats_for_wa["tokens_in"]
        if "output_tokens" not in stats_for_wa and "tokens_out" in stats_for_wa:
            stats_for_wa["output_tokens"] = stats_for_wa["tokens_out"]

        ext = compute_report_metrics(
            md_text,
            ar_objs,
            model_name=model_name,
            llm_stats=stats_for_wa,
        )
        if isinstance(ext, Mapping):
            merged = dict(fallback)
            merged.update(ext)
            # 同步两套别名键，保证 W-A / W-B / W-D 任一消费方读取均一致
            if "header_risk_same_source" in ext:
                merged["head_risk_same_source_count"] = ext["header_risk_same_source"]
            else:
                merged["header_risk_same_source"] = merged[
                    "head_risk_same_source_count"
                ]
            if merged.get("tokens_in", 0) == 0 and fallback.get("tokens_in", 0) > 0:
                merged["tokens_in"] = fallback["tokens_in"]
            if merged.get("tokens_out", 0) == 0 and fallback.get("tokens_out", 0) > 0:
                merged["tokens_out"] = fallback["tokens_out"]
            merged["tokens_total"] = int(merged.get("tokens_in", 0)) + int(
                merged.get("tokens_out", 0)
            )
            return merged
    except Exception:
        pass
    fallback["header_risk_same_source"] = fallback["head_risk_same_source_count"]
    return fallback


# ── 核心渲染入口 ────────────────────────────────────────────────────────


# 「一、今日要点」与 sidecar `top_points` 数量上下限（N-2）
TOP_POINTS_MIN = 3
TOP_POINTS_MAX = 5


def _select_top_points(
    must_read_list: Sequence[dict[str, Any]],
    worth_list: Sequence[dict[str, Any]],
    merged_child_ids: set[str] | frozenset[str] = frozenset(),
    *,
    min_items: int = TOP_POINTS_MIN,
    max_items: int = TOP_POINTS_MAX,
) -> list[dict[str, Any]]:
    """选择「一、今日要点」与 sidecar `top_points`（N-2 补足规则）.

    - 必读 >= min_items (3) 篇：直接取必读（按排序上限 max_items=5 篇）；
    - 必读 < min_items (3) 篇：按排序从 `worth_reading` 补足 top `(min_items - len(must_read))` 篇，
      优先非同事件附属篇并按 (id, url) 严格去重；
    - 必读 + 值得关注总计 < min_items（如薄日）：有多少出多少，绝不编造、绝不从参考/市场资讯硬凑。
    """
    chosen: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    def _try_add(art: dict[str, Any]) -> bool:
        aid = str(art.get("id") or "")
        url = str(art.get("url") or "")
        if aid and aid in seen_ids:
            return False
        if url and url in seen_urls:
            return False
        if aid:
            seen_ids.add(aid)
        if url:
            seen_urls.add(url)
        chosen.append(art)
        return True

    for art in must_read_list:
        if len(chosen) >= max_items:
            break
        _try_add(art)

    if len(chosen) < min_items:
        primary_worth = [a for a in worth_list if a.get("id") not in merged_child_ids]
        child_worth = [a for a in worth_list if a.get("id") in merged_child_ids]
        for art in (*primary_worth, *child_worth):
            if len(chosen) >= min_items:
                break
            if not art.get("quality_passed", True):
                continue
            _try_add(art)

    return chosen


def _derive_must_read_empty_reason(
    articles: Sequence[dict[str, Any]], counts: Mapping[str, int]
) -> str:
    if counts["must_read"] > 0:
        return ""
    if counts["total"] == 0:
        return "今日无新增文章"
    if counts["passed"] == 0:
        return "今日新增文章均未通过质量检测（短帖或正文过短）"

    demoted_from_mr = Counter(
        a["demoted_reason"]
        for a in articles
        if a["demoted_reason"] in ("reprint", "account_quota", "no_verifiable_data")
    )
    if demoted_from_mr:
        parts = [
            f"{cnt} 篇因{_format_demoted_reason(reason)}"
            for reason, cnt in demoted_from_mr.items()
        ]
        return "；".join(parts)
    return "今日有效文章未同时满足评分门槛（≥60 分）与可核数据门槛"


def render_report_v2(
    articles: Iterable[Any],
    *,
    date: str | None = None,
    model_name: str = "deepseek-v4-1-flash-260910",
    crawl_stats: Mapping[str, Any] | None = None,
    accounts_info: Mapping[str, Any] | None = None,
    event_groups: Sequence[Mapping[str, Any]] | None = None,
    dedupe_hits: Mapping[str, Any] | None = None,
    llm_stats: Mapping[str, Any] | None = None,
    analysis_seconds: float = 0.0,
    data_cutoff: str | None = None,
    generated_at: datetime | None = None,
    shadow: bool = False,
) -> tuple[str, dict[str, Any]]:
    """渲染 V2.0 日报 Markdown 与完整 `{date}.json` sidecar 数据.

    Returns:
        (md_text, json_payload)
    """
    now = generated_at or datetime.now()
    date_str = date or now.strftime("%Y-%m-%d")
    try:
        weekday = WEEKDAY_CN[datetime.strptime(date_str, "%Y-%m-%d").weekday()]
    except ValueError:
        weekday = WEEKDAY_CN[now.weekday()]
    cutoff = data_cutoff or now.strftime("%H:%M")

    norm_articles = [_normalize_article(a) for a in articles]

    # 分类统计
    must_read_list = sorted(
        [a for a in norm_articles if a["priority"] == "must_read"],
        key=_priority_sort_key,
    )
    worth_list = sorted(
        [a for a in norm_articles if a["priority"] == "worth_reading"],
        key=_priority_sort_key,
    )
    news_list = sorted(
        [a for a in norm_articles if a["priority"] == "market_news"],
        key=_priority_sort_key,
    )
    ref_list = [a for a in norm_articles if a["priority"] == "reference"]

    passed_count = sum(1 for a in norm_articles if a["quality_passed"])
    ref_with_sum = sum(1 for a in ref_list if a["quality_passed"] and a["summary"])
    counts = {
        "total": len(norm_articles),
        "passed": passed_count,
        "failed_quality": len(norm_articles) - passed_count,
        "must_read": len(must_read_list),
        "worth_reading": len(worth_list),
        "market_news": len(news_list),
        "reference": len(ref_list),
        "reference_with_summary": ref_with_sum,
    }

    analysis_timed_out = sum(
        1 for a in norm_articles if a["demoted_reason"] == "analysis_timeout"
    )
    coverage = build_coverage_info(
        crawl_stats=crawl_stats,
        accounts_info=accounts_info,
        analysis_timed_out=analysis_timed_out,
    )

    # 薄日判定：有效文章 ≤3 篇（含 0 篇）
    thin_day = passed_count <= 3

    # 市场覆盖 & 热门股票（按文章出现频次去重计数，修 T1-2 口径）
    market_order: list[str] = []
    stock_article_counter: Counter[str] = Counter()
    for a in norm_articles:
        if not a["quality_passed"]:
            continue
        for m in a["markets"]:
            if m != "其他" and m not in market_order:
                market_order.append(m)
        for st in dict.fromkeys(a["stocks"]):
            stock_article_counter[st] += 1

    hot_stocks = [
        {"stock": s, "count": c} for s, c in stock_article_counter.most_common(5)
    ]

    # 值得关注事件分组（DD-5）
    wr_groups, merged_child_ids = _build_worth_reading_event_groups(
        worth_list, provided_groups=event_groups
    )

    # top_points（给 {date}.json 和「一、今日要点」；必读 <3 时从值得关注补足至最多 3 条，上限 5 条）
    top_point_articles = _select_top_points(
        must_read_list,
        worth_list,
        merged_child_ids=merged_child_ids,
    )
    top_points = [
        {
            "uid": a["uid"],
            "article_id": a["article_id"],
            "author": a["author"],
            "title": a["title"],
            "stocks": a["stocks"][:3],
            "summary": a["summary"],
            "url": a["url"],
            "priority": a["priority"],
            "backfilled": a["priority"] != "must_read",
        }
        for a in top_point_articles
    ]
    must_read_empty_reason = _derive_must_read_empty_reason(norm_articles, counts)

    has_mock = any(a["mock"] for a in norm_articles)

    # ── 组装 Markdown ──
    lines: list[str] = [
        f"# 📊 价值投资日报 · {date_str}（{weekday}）",
        "",
        *_format_coverage_banner(coverage, counts, cutoff),
    ]

    if thin_day:
        if counts["total"] == 0:
            lines.append("> **薄日提示**：今日无新增文章，保持最小结构以供下游对账。")
        else:
            lines.append(
                f"> **薄日提示**：今日有效文章较少（{passed_count} 篇），采用精简速览版式，不展开五维深度评价。"
            )

    lines.append("")

    if has_mock:
        lines.extend(
            [
                "## ⚠️ 分析警告",
                "",
                "❗ **未配置 API Key**，当前分析为模拟结果，不反映真实文章质量。",
                "",
            ]
        )

    # 顶部一行目录锚点
    lines.extend(
        [
            "- [一、今日要点](#一今日要点) · [二、优先级分类](#二优先级分类) · [三、今日核心观点速览](#三-今日核心观点速览) · [四、文章详情](#四文章详情) · [附录](#附录数据质量与生成信息)",
            "",
            "---",
            "",
            "## 一、今日要点",
            "",
        ]
    )

    # 注意 DD-1：速览是 summary 的唯一出现处；今日要点展示标题 + 标的 + 首条可核数据 + 链接，零 summary 重复！
    # N-2：必读 <3 时自动由 worth_reading 补足至最多 3 条；2 空格缩进守 push_feishu._section_items 契约。
    if not must_read_list:
        lines.append(f"- 今日无必读：{must_read_empty_reason}。")
        if top_point_articles:
            lines.append("")

    for i, a in enumerate(top_point_articles, 1):
        stock_tag = f" · {'/'.join(a['stocks'][:2])}" if a["stocks"] else ""
        signal = ""
        if a["verifiable_facts"]:
            f0 = a["verifiable_facts"][0]
            sig = _format_verifiable_fact_item(
                {
                    "fact": f0.get("fact", ""),
                    "value": f0.get("value", ""),
                    "unit": f0.get("unit", ""),
                    "quote": "",
                }
            )
            if sig:
                signal = f" — 关键数据：{clip_sentence(sig, 50)}"
        prefix = "【值得关注】" if a["priority"] != "must_read" else ""
        lines.append(
            f"  {i}. {prefix}**{a['title']}**（{a['author']}{stock_tag}）{signal} · [原文]({a['url']})"
        )

    # 二、优先级分类（C-2 严格 4 行）
    market_desc = "、".join(market_order) if market_order else "暂无股票覆盖"
    hot_stock_desc = (
        "、".join(f"{h['stock']}×{h['count']}" for h in hot_stocks)
        if hot_stocks
        else "暂无"
    )
    lines.extend(
        [
            "",
            "---",
            "",
            "## 二、优先级分类",
            "",
            "| 优先级 | 数量 | 说明 |",
            "|--------|------|------|",
            f"| 🔴 必读 | {counts['must_read']} | 高质量深度分析（含可核数据、同账号≤1） |",
            f"| 🟡 值得关注 | {counts['worth_reading']} | 有价值的观点和分析 |",
            f"| 📰 市场资讯 | {counts['market_news']} | 收评、IPO新闻、盘面资讯 |",
            f"| 🔵 参考 | {counts['reference']} | 短状态、降级或一般信息（有效篇附摘要） |",
            "",
            f"- **市场覆盖**：{market_desc}",
            f"- **热门股票（按出现次数）**：{hot_stock_desc}",
            "",
            "---",
            "",
            "## 三、📌 今日核心观点速览",
            "",
            "### 🔴 核心观点",
            "",
        ]
    )

    # 速览：先必读、后值得关注；每条带 [原文](url)；同事件附属篇不在速览重复 summary（留到事件合并块呈现）
    # 同 (author, main_stock) 聚合（兼容既有 DD-4）
    core_candidates = must_read_list + [
        a for a in worth_list if a["id"] not in merged_child_ids
    ]
    core_groups: dict[tuple[str, str], dict[str, Any]] = {}
    core_order: list[tuple[str, str]] = []
    for a in core_candidates:
        if not a["quality_passed"] or not a["summary"]:
            continue
        main_stock = a["stocks"][0] if a["stocks"] else ""
        key = (a["author"], main_stock) if main_stock else (a["author"], a["id"])
        stock_str = "、".join(a["stocks"][:2])
        if key not in core_groups:
            core_groups[key] = {
                "author": a["author"],
                "stock_str": stock_str,
                "summary": a["summary"],
                "url": a["url"],
                "score": a["score"],
                "alt": [],
                "n": 1,
            }
            core_order.append(key)
        else:
            item = core_groups[key]
            item["n"] += 1
            if a["score"] > item["score"]:
                item["alt"].append((item["summary"], item["url"]))
                item["summary"] = a["summary"]
                item["url"] = a["url"]
                item["score"] = a["score"]
                item["stock_str"] = stock_str or item["stock_str"]
            else:
                item["alt"].append((a["summary"], a["url"]))

    if core_order:
        for key in core_order:
            it = core_groups[key]
            head = f"- **{it['author']}**" + (
                f"「{it['stock_str']}」" if it["stock_str"] else ""
            )
            line = f"{head}：{it['summary']} [原文]({it['url']})"
            if it["alt"]:
                teasers = [
                    f"{clip_sentence(s, 50)} [原文]({u})"
                    for s, u in it["alt"][:2]
                    if s.strip()
                ]
                line += f"（共 {it['n']} 篇，另：{'；'.join(teasers)}）"
            lines.append(line)
    else:
        lines.append("- 今日无必读或值得关注的核心观点提炼。")

    # C-5 & DD-2：保留 ### ⚠️ 风险与机会，内容写一行指针，绝不复制篇内 key_risks
    lines.extend(
        [
            "",
            "### ⚠️ 风险与机会",
            "",
            "- → 见各篇「关键风险」。",
            "",
            "---",
            "",
            "## 四、文章详情",
            "",
        ]
    )

    # 必读段（C-3 / C-4 / C-7）
    if must_read_list:
        lines.extend(["### 🔴 必读", ""])
        for idx, a in enumerate(must_read_list, 1):
            if thin_day:
                lines.extend(_render_article_thin(idx, a))
            else:
                lines.extend(_render_article_full(idx, a))

    # 值得关注段（C-3 / C-4 / C-7 + 主题分组 + DD-5 事件合并）
    if wr_groups:
        lines.extend(["### 🟡 值得关注", ""])
        by_topic: dict[str, list[dict[str, Any]]] = {}
        for g in wr_groups:
            by_topic.setdefault(g["topic_category"], []).append(g)

        sorted_topics = sorted(
            by_topic.keys(),
            key=lambda t: -sum(g["total_score"] for g in by_topic[t]),
        )
        wr_idx = 1
        for topic in sorted_topics:
            topic_groups = sorted(by_topic[topic], key=lambda g: -g["total_score"])
            article_cnt = sum(1 + len(g["children"]) for g in topic_groups)
            emoji = TOPIC_EMOJI.get(topic, "📌")
            # 用粗体而非 ####，既保视觉分组又防止 push_feishu._section_items 误抓分组头（C-7）
            lines.extend([f"**{emoji} {topic}（{article_cnt}篇）**", ""])
            for g in topic_groups:
                if thin_day:
                    lines.extend(_render_article_thin(wr_idx, g["primary"]))
                    wr_idx += 1
                    for child in g["children"]:
                        lines.extend(_render_article_thin(wr_idx, child))
                        wr_idx += 1
                else:
                    lines.extend(
                        _render_article_full(
                            wr_idx,
                            g["primary"],
                            children=g["children"],
                            event_key=g["event_key"],
                        )
                    )
                    wr_idx += 1

    # 市场资讯段（C-3 / C-4 / C-9）
    if news_list:
        lines.extend(["### 📰 市场资讯", ""])
        for idx, a in enumerate(news_list, 1):
            lines.extend(_render_market_news_item(idx, a))

    # 参考段（C-3 / C-9，有效文章 100% 渲染 summary 一行）
    if ref_list:
        lines.extend(["### 🔵 参考", ""])
        for idx, a in enumerate(ref_list, 1):
            lines.extend(_render_reference_item(idx, a))
        lines.append("")

    # 若四段全空（0 新增日），给出清晰占位避免空骨架过小
    if not (must_read_list or wr_groups or news_list or ref_list):
        lines.extend(
            [
                "### 🔵 参考",
                "",
                "- 今日各监控账号暂无新增文章，待下一轮采集更新。",
                "",
            ]
        )

    # 先拼附录前半所需的统计摘要（先用基础统计，再在渲染完整 md 后计算精确 metrics 回填）
    demotions = [
        {
            "id": a["id"],
            "author": a["author"],
            "title": a["title"],
            "from_priority": "must_read"
            if a["demoted_reason"] in ("reprint", "account_quota", "no_verifiable_data")
            else "unknown",
            "to_priority": a["priority"],
            "reason": a["demoted_reason"],
        }
        for a in norm_articles
        if a["demoted_reason"]
    ]
    demote_counter = Counter(d["reason"] for d in demotions)
    demote_desc = (
        "；".join(
            f"{_format_demoted_reason(r)} {c} 篇" for r, c in demote_counter.items()
        )
        if demote_counter
        else "无"
    )

    llm_stats_dict = dict(llm_stats or {})
    llm_calls = int(
        llm_stats_dict.get("llm_calls") or llm_stats_dict.get("total_calls") or 0
    )
    tokens_in = int(
        llm_stats_dict.get("tokens_in")
        or llm_stats_dict.get("input_tokens")
        or sum(a["tokens_in"] for a in norm_articles)
    )
    tokens_out = int(
        llm_stats_dict.get("tokens_out")
        or llm_stats_dict.get("output_tokens")
        or sum(a["tokens_out"] for a in norm_articles)
    )
    tokens_total = tokens_in + tokens_out

    # 爬取状态文末行（兼容现状）
    if coverage["enabled_accounts"] > 0:
        if coverage["failed"] > 0 or coverage["has_gap"]:
            fallback_fail = f"失败 {coverage['failed']} 个"
            crawl_status = (
                f"⚠️ {coverage['successful']}/{coverage['enabled_accounts']} 启用账号成功"
                f"（{coverage['gap_summary'] or fallback_fail}）"
            )
        else:
            crawl_status = f"✅ {coverage['successful']}/{coverage['enabled_accounts']} 启用账号全部成功"
    else:
        crawl_status = "✅ 爬取统计未提供"

    # 构造占位附录先算一次精确 metrics，再填入正式附录（绝不重复模型名！）
    def _assemble(metrics_preview: Mapping[str, Any] | None) -> str:
        tail = [
            "---",
            "",
            "## 附录：数据质量与生成信息",
            "",
            f"- **覆盖**：启用账号 {coverage['successful']}/{coverage['enabled_accounts'] or coverage['total_users']}；缺片：{coverage['gap_summary'] or '无'}",
            # 对齐点 #1：严格不重复 model_name，全文仅文末 *分析模型* 唯一 1 次
            f"- **分析统计**：调用 {llm_calls} 次 · token 输入 {tokens_in:,} / 输出 {tokens_out:,}（共 {tokens_total:,}）· 耗时 {analysis_seconds:.1f} 秒",
        ]
        if metrics_preview is not None:
            tail.append(
                f"- **质量自检**：逐字重复率 {metrics_preview['duplicate_char_ratio']:.1%}"
                f" · 长句重复 {metrics_preview['repeated_long_sentences']}"
                f" · 标题截断 {metrics_preview['title_truncated_ratio']:.1%}"
                f" · 长文截断 {metrics_preview['truncated_articles']} 篇"
            )
        tail.extend(
            [
                f"- **降级记录**：{demote_desc}",
                "- 本报告为个人研究线索整理，不构成投资建议。",
                "",
                "---",
                "",
                f"*报告生成时间：{now.strftime('%Y-%m-%d %H:%M:%S')}*",
                f"*分析模型：{model_name}*",
                f"*爬取状态：{crawl_status}*",
                f"*新增文章：{counts['total']} 篇*",
            ]
        )
        return "\n".join(lines + tail) + "\n"

    draft_md = _assemble(None)
    metrics = _compute_metrics(draft_md, norm_articles, model_name, llm_stats_dict)
    md_text = _assemble(metrics)
    # 最终以成稿复算一遍，保证 metrics 与落盘 md 逐字节一致
    metrics = _compute_metrics(md_text, norm_articles, model_name, llm_stats_dict)

    # V2.1 D 观察指标：详写文章（非薄日）被打「续」标记的篇数（必读 + 值得关注主篇）
    continuation_marked_count = 0
    if not thin_day:
        for a in list(must_read_list) + [g["primary"] for g in wr_groups]:
            cont = a.get("continuation")
            if cont and int(cont.get("prev_count_7d") or 0) >= 1:
                continuation_marked_count += 1
    metrics["continuation_marked_count"] = continuation_marked_count

    # 组装 dedupe_hits（合并 W-A 传入与渲染层统计）
    hits: dict[str, Any] = {
        "dd1_summary_removed": sum(
            1
            for a in norm_articles
            if a["priority"] in ("must_read", "worth_reading") and a["summary"]
        ),
        "dd2_head_risks_pointer": True,
        "dd3_meta_lines_removed": sum(
            3 for a in norm_articles if a["priority"] in ("must_read", "worth_reading")
        ),
        "dd5_event_groups_merged": sum(1 for g in wr_groups if g["children"]),
        "dd5_core_points_deduped": 0,
        "ln1_cliche_removed": 0,
        "ln2_empty_dims_dropped": 0,
        "ln2_long_paras_split": 0,
    }
    if dedupe_hits:
        hits.update(dict(dedupe_hits))

    selected_summary = [
        {
            "id": a["id"],
            "uid": a["uid"],
            "article_id": a["article_id"],
            "author": a["author"],
            "title": a["title"],
            "url": a["url"],
            "publish_ts": a["publish_ts"],
            "priority": a["priority"],
            "score": a["score"],
            "scores": a["scores"],
            "importance": a["importance"],
            "category": a["category"],
            "topic_category": a["topic_category"],
            "stocks": a["stocks"],
            "event_key": a["event_key"],
            "verifiable_facts_count": len(a["verifiable_facts"]),
            "is_reprint": a["is_reprint"],
            "demoted_reason": a["demoted_reason"],
            "content_chars": a["content_chars"],
            "truncated": a["truncated"],
        }
        for a in (must_read_list + worth_list + news_list)
    ]

    event_groups_json = [
        {
            "event_key": g["event_key"],
            "topic_category": g["topic_category"],
            "primary_id": g["primary"]["id"],
            "article_ids": [g["primary"]["id"]] + [c["id"] for c in g["children"]],
            "count": 1 + len(g["children"]),
        }
        for g in wr_groups
        if g["event_key"]
    ]

    json_payload: dict[str, Any] = {
        "schema_version": "2.0",
        "report_version": "v2",
        "date": date_str,
        "weekday": weekday,
        "generated_at": now.strftime("%Y-%m-%dT%H:%M:%S"),
        "data_cutoff": cutoff,
        "model_name": model_name,
        "thin_day": thin_day,
        "shadow": shadow,
        "coverage": coverage,
        "counts": counts,
        "markets": market_order,
        "hot_stocks": hot_stocks,
        "top_points": top_points,
        "must_read_empty_reason": must_read_empty_reason,
        "no_must_read_reason": must_read_empty_reason,
        "selected": selected_summary,
        "event_groups": event_groups_json,
        "articles": norm_articles,
        "demotions": demotions,
        "dedupe_hits": hits,
        "metrics": metrics,
    }

    return md_text, json_payload
