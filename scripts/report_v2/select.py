"""T1-5 选文与分级规则模块（HC-01/02/04/07/08 + 题材裁剪 + 参考摘要数据）。"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

from analyzer import (  # noqa: E402
    _is_reprint,
    _is_truthy,
    classify_stock_market,
)

from .schema import (  # noqa: E402
    ArticleResultV2,
    DEMOTED_REASON_LABELS,
    from_article_result,
    load_report_v2_config,
)

_PRIORITY_ORDER = {
    "must_read": 0,
    "worth_reading": 1,
    "market_news": 2,
    "reference": 3,
}


def select_articles_v2(
    articles: list[dict[str, Any]],
    results: list[dict[str, Any]],
    config: dict[str, Any] | None = None,
) -> list[ArticleResultV2]:
    """执行 V2 选文规则并返回规范排序后的 `list[ArticleResultV2]`。

    规则顺序（在既有 `classify_priority` 之后）：
    1. HC-07：晒收益/账户流水直接压到 `reference`（`pnl_showoff`）
    2. HC-01：转载/汇编封顶 `worth_reading`（`reprint`）
    3. 质检不通过短帖标 `short_post`（若尚未有降级原因）
    4. HC-04：必读必须满足 `len(verifiable_facts) >= min_verifiable_facts`（默认 1），
       否则降 `worth_reading`（`no_verifiable_data`）
    5. HC-02：同账号每日必读 ≤ `max_must_read_per_author`（默认 1，含海豚研究君 ≤1），
       保留 `(score, importance, len(verifiable_facts))` 最高者，其余降 `worth_reading`（`account_quota`）
    6. 排序：必读按 `(-score, -importance, -len(verifiable_facts))`；
       值得关注按 `(-score, -importance)`；市场资讯按 `-score`；参考有效优先于无效。
    """
    cfg = config if config is not None else load_report_v2_config()
    sel_cfg = cfg.get("selection", {})
    dedupe_cfg = cfg.get("dedupe", {})

    max_per_author = int(sel_cfg.get("max_must_read_per_author", 1))
    min_facts = int(sel_cfg.get("min_verifiable_facts_for_must_read", 1))
    max_quote_chars = int(sel_cfg.get("max_quote_chars", 40))
    max_facts = int(sel_cfg.get("max_verifiable_facts", 5))
    ref_summary_max = int(dedupe_cfg.get("reference_summary_max_chars", 40))

    items: list[ArticleResultV2] = []
    for idx, (article, result) in enumerate(zip(articles, results)):
        item = from_article_result(
            article,
            result,
            classify_market_fn=classify_stock_market,
            is_reprint_fn=_is_reprint,
            is_truthy_fn=_is_truthy,
            max_quote_chars=max_quote_chars,
            max_verifiable_facts=max_facts,
            reference_summary_max_chars=ref_summary_max,
        )

        # 0. 短帖 / 质检未通过兜底标注
        if not item.quality_passed:
            item.priority = "reference"
            if not item.demoted_reason and any(
                "正文为空或过短" in issue for issue in item.issues
            ):
                item.demoted_reason = "short_post"
        else:
            # 1. HC-07 晒收益降级（幂等兜底，防调用方跳过 analyzer 内置钩子）
            if item.is_pnl_showoff and item.priority != "reference":
                item.priority = "reference"
                item.demoted_reason = item.demoted_reason or "pnl_showoff"

            # 2. HC-01 转载/汇编封顶值得关注
            if item.priority == "must_read" and item.is_reprint:
                item.priority = "worth_reading"
                item.demoted_reason = item.demoted_reason or "reprint"

            # 3. HC-04 可核数据门槛
            if item.priority == "must_read" and len(item.verifiable_facts) < min_facts:
                item.priority = "worth_reading"
                item.demoted_reason = item.demoted_reason or "no_verifiable_data"

        # 暂存原始顺序用于平分稳定排序
        item._orig_idx = idx  # type: ignore[attr-defined]
        items.append(item)

    # 4. HC-02 同账号每日必读 ≤ max_per_author（含 W-06 海豚研究君 ≤1）
    by_author: dict[str, list[ArticleResultV2]] = defaultdict(list)
    for item in items:
        if item.priority == "must_read":
            by_author[item.author.strip()].append(item)

    for _author, group in by_author.items():
        if len(group) <= max_per_author:
            continue
        group.sort(
            key=lambda x: (
                -x.score,
                -x.importance,
                -len(x.verifiable_facts),
                getattr(x, "_orig_idx", 0),
            )
        )
        for demoted_item in group[max_per_author:]:
            demoted_item.priority = "worth_reading"
            demoted_item.demoted_reason = demoted_item.demoted_reason or "account_quota"

    # 5. 分桶排序
    def _sort_key(x: ArticleResultV2):
        p_rank = _PRIORITY_ORDER.get(x.priority, 9)
        orig = getattr(x, "_orig_idx", 0)
        if x.priority == "must_read":
            return (p_rank, 0, -x.score, -x.importance, -len(x.verifiable_facts), orig)
        if x.priority == "worth_reading":
            return (p_rank, 0, -x.score, -x.importance, 0, orig)
        if x.priority == "market_news":
            return (p_rank, 0, -x.score, 0, 0, orig)
        # reference: 有效文章（有 summary）排在无效短帖前
        return (p_rank, 0 if x.quality_passed else 1, -x.score, 0, 0, orig)

    items.sort(key=_sort_key)
    for item in items:
        if item.demoted_reason and item.demoted_reason not in item.demoted_reasons:
            item.demoted_reasons.append(item.demoted_reason)
        if hasattr(item, "_orig_idx"):
            delattr(item, "_orig_idx")

    return items


def group_by_priority(
    items: list[ArticleResultV2],
) -> dict[str, list[ArticleResultV2]]:
    """按优先级分组，始终包含全部 4 个桶键。"""
    grouped: dict[str, list[ArticleResultV2]] = {
        "must_read": [],
        "worth_reading": [],
        "market_news": [],
        "reference": [],
    }
    for item in items:
        bucket = item.priority if item.priority in grouped else "reference"
        grouped[bucket].append(item)
    return grouped


def no_must_read_reason(items: list[ArticleResultV2]) -> str | None:
    """当必读=0 时生成可读原因说明（供要点区与质量检查 Q4 使用）。"""
    if any(i.priority == "must_read" for i in items):
        return None
    if not items:
        return "今日无新增文章"
    valid = [i for i in items if i.quality_passed]
    if not valid:
        return "今日无通过质量检测的有效文章"

    demoted_counts: dict[str, int] = defaultdict(int)
    for item in valid:
        if item.demoted_reason in {
            "reprint",
            "no_verifiable_data",
            "account_quota",
            "pnl_showoff",
        }:
            demoted_counts[item.demoted_reason] += 1

    if demoted_counts:
        parts = [
            f"{cnt} 篇因{DEMOTED_REASON_LABELS.get(reason, reason)}降级"
            for reason, cnt in demoted_counts.items()
        ]
        return "今日无必读：" + "、".join(parts)
    return "今日无必读：有效文章综合评分均低于 60 分门槛"


def summarize_reference_items(
    items: list[ArticleResultV2],
    max_chars: int = 40,
) -> list[dict[str, Any]]:
    """T1-2 参考摘要数据字段：有效参考文章必带截断后 summary，无效参考带 issues。"""
    out: list[dict[str, Any]] = []
    for item in items:
        if item.priority != "reference":
            continue
        summary = item.reference_summary
        if item.quality_passed and not summary and item.summary:
            s = item.summary.strip()
            summary = s if len(s) <= max_chars else s[: max_chars - 1] + "…"
        out.append(
            {
                "id": item.id,
                "title": item.title,
                "url": item.url,
                "author": item.author,
                "quality_passed": item.quality_passed,
                "summary": summary if item.quality_passed else "",
                "issues": list(item.issues),
                "demoted_reason": item.demoted_reason,
                "demoted_label": item.demoted_label(),
            }
        )
    return out
