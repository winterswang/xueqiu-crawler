"""T2-1 去重/啰嗦 5+3 规则与报告质量指标 metrics 模块。

覆盖规则：
- DD-1：摘要只出现一次（速览保留，删篇末「**总结**：」行；校验指标 summary_occurrences）
- DD-2：头部风险不复述（`### ⚠️ 风险与机会` 写 pointer 一行；校验 header_risk_same_source=0）
- DD-3：模板元信息瘦身（模型名文末 ≤1 次，无「**… 分析：**」行，校验 meta_line_ratio）
- DD-4：同作者同标的合并（沿用已实现逻辑）
- DD-5：同 `event_key` 的「值得关注」文章合并为事件块（首篇完整 + 其余 summary 一行；块内 core_points difflib>0.8 去重）
- LN-1：套话 / 元描述 / 免责声明正则删句
- LN-2：空转段省略 + 长段（>220 字）按句末拆分（纯排版不改字）
- LN-3：Prompt 去套式（在 analyzer._build_prompt 落地）
"""

from __future__ import annotations

import difflib
import re
from collections import Counter, defaultdict
from typing import Any

from .schema import (
    ArticleResultV2,
    load_report_v2_config,
)

# DD-2 头部风险段固定 pointer 文案（保留 `### ⚠️ 风险与机会` 标题以满足契约 C-5）
HEADER_RISK_POINTER = "→ 见各篇「关键风险」。"

# LN-1 套话 / 元叙述 / 免责声明正则
_FILLER_PREFIX_RE = re.compile(
    r"(?:^|(?<=[。！？；\n]))\s*"
    r"(?:综上所述|总的来说|总而言之|总体而言|整体而言|需要注意的是|值得注意的是|需要指出的是)"
    r"[，,：:\s]*"
)

_FILLER_SENTENCE_RES = [
    re.compile(
        r"(?:^|(?<=[。！？\n]))\s*"
        r"(?:作为\s*(?:AI|人工智能|大语言模型)[^。！？\n]*[。！？]?)"
    ),
    re.compile(
        r"(?:^|(?<=[。！？\n]))\s*"
        r"(?:希望对(?:您|你)有所帮助[。！]?)"
    ),
    re.compile(
        r"(?:^|(?<=[。！？\n]))\s*"
        r"(?:以上(?:内容|分析|观点)?仅供参考[，,、]?\s*不构成(?:任何)?投资建议[。！]?)"
    ),
    re.compile(
        r"(?:^|(?<=[。！？\n]))\s*"
        r"(?:本文(?:主要)?(?:分析|梳理|探讨|讨论|介绍|回顾)了[^。！？\n]{0,40}[。！？])"
    ),
]

# LN-2 空转句 / 空转段特征（非公司研究强套公司维度的典型废话）
_EMPTY_SPIN_PATTERNS = (
    re.compile(r"本文并非公司研究[^。！？\n]*[。！？]?"),
    re.compile(
        r"本文(?:为|属于)行业(?:深度)?梳理[，,]?\s*未(?:直接)?(?:涉及|评价)具体公司管理层[^。！？\n]*[。！？]?"
    ),
    re.compile(
        r"本文未(?:直接)?(?:涉及|披露|提及|评价)(?:具体)?(?:公司)?(?:管理层|商业模式|竞争格局)[^。！？\n]*[。！？]?"
    ),
    re.compile(r"文章未披露具体管理层信息[^。！？\n]*[。！？]?"),
    re.compile(
        r"无法对(?:具体)?(?:公司)?管理层(?:直接)?(?:定级|评估|评价)[^。！？\n]*[。！？]?"
    ),
    re.compile(r"无具体公司(?:管理层|商业模式)可(?:评|分析)[^。！？\n]*[。！？]?"),
)

_EMPTY_SPIN_DETECT_RE = re.compile(
    r"本文并非公司研究|未(?:直接)?(?:涉及|评价)具体公司管理层|"
    r"无法对管理层直接定级|文章未披露具体管理层信息|本文未涉及管理层"
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？；!?])")


def clean_filler_text(text: str) -> str:
    """LN-1：清理套话前缀、AI 元描述与篇内免责句。"""
    if not text:
        return ""
    cleaned = text.strip()
    for pat in _FILLER_SENTENCE_RES:
        cleaned = pat.sub("", cleaned)
    cleaned = _FILLER_PREFIX_RE.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip(" ，,；;:")


def is_empty_spin_text(text: str) -> bool:
    """LN-2：判断文本是否整段都是题材空转废话。"""
    if not text or not text.strip():
        return True
    stripped = text.strip()
    if _EMPTY_SPIN_DETECT_RE.search(stripped):
        residual = strip_empty_spin_sentences(stripped)
        if len(residual) < 20:
            return True
    return False


def strip_empty_spin_sentences(text: str) -> str:
    """LN-2：剔除段落中混入的空转句，保留有实质信息的句子。"""
    if not text:
        return ""
    out = text.strip()
    for pat in _EMPTY_SPIN_PATTERNS:
        out = pat.sub("", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    return out.strip(" ，,；;:")


def split_long_paragraph(text: str, max_chars: int = 220) -> str:
    """LN-2：对超过 `max_chars` 的单段按句末标点拆分为多段（纯排版，不改字）。"""
    if not text:
        return ""
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    out_paragraphs: list[str] = []

    for para in paragraphs:
        if len(para) <= max_chars:
            out_paragraphs.append(para)
            continue

        sentences = [s for s in _SENTENCE_SPLIT_RE.split(para) if s]
        if len(sentences) <= 1:
            out_paragraphs.append(para)
            continue

        current = ""
        for sent in sentences:
            if not current:
                current = sent
            elif len(current) + len(sent) <= max_chars:
                current += sent
            else:
                out_paragraphs.append(current.strip())
                current = sent
        if current:
            out_paragraphs.append(current.strip())

    return "\n\n".join(out_paragraphs)


def _dedupe_core_points(
    points: list[str],
    existing: list[str],
    threshold: float = 0.8,
) -> list[str]:
    """DD-5 辅助：按 difflib 相似度过滤重复 core_points。"""
    kept: list[str] = []
    pool = list(existing)
    for pt in points:
        clean_pt = pt.strip()
        if not clean_pt:
            continue
        if any(
            difflib.SequenceMatcher(None, clean_pt, ref).ratio() > threshold
            for ref in pool
        ):
            continue
        kept.append(clean_pt)
        pool.append(clean_pt)
    return kept


def group_worth_reading_by_event(
    items: list[ArticleResultV2],
    sim_threshold: float = 0.8,
) -> list[dict[str, Any]]:
    """DD-5：将同 `event_key` 的「值得关注」文章（≥2 篇）合并为一个事件块。

    - 首篇（score/importance/word_count 最高）完整展示；
    - 其余篇标记 `merged_into = primary.id`（未有其他降级原因时同步记 `same_event_merged`），
      渲染时各给一行 `- **作者**：summary [原文](url)`；
    - 块内 `core_points` 做 difflib > `sim_threshold` 去重。
    - 必读段（`must_read`）保持逐篇，不参与合并。
    """
    buckets: dict[str, list[ArticleResultV2]] = defaultdict(list)
    for item in items:
        if item.priority != "worth_reading":
            continue
        ek = (item.event_key or "").strip()
        if not ek:
            continue
        buckets[ek.lower()].append(item)

    event_groups: list[dict[str, Any]] = []
    for _norm_key, group in buckets.items():
        if len(group) < 2:
            continue
        group.sort(key=lambda x: (-x.score, -x.importance, -x.word_count, x.id))
        primary = group[0]
        companions = group[1:]

        primary_points = _dedupe_core_points(primary.core_points, [], sim_threshold)
        primary.core_points = primary_points
        accumulated_points = list(primary_points)

        merged_ids: list[str] = []
        merged_summaries: list[dict[str, str]] = []
        deduped_pts_count = 0
        for comp in companions:
            comp.merged_into = primary.id
            if not comp.demoted_reason:
                comp.demoted_reason = "event_merged"
            if "event_merged" not in comp.demoted_reasons:
                comp.demoted_reasons.append("event_merged")
            before_pts = len(comp.core_points)
            comp.core_points = _dedupe_core_points(
                comp.core_points, accumulated_points, sim_threshold
            )
            deduped_pts_count += max(0, before_pts - len(comp.core_points))
            accumulated_points.extend(comp.core_points)
            merged_ids.append(comp.id)
            merged_summaries.append(
                {
                    "id": comp.id,
                    "author": comp.author,
                    "title": comp.title,
                    "summary": comp.summary,
                    "url": comp.url,
                }
            )

        event_groups.append(
            {
                "event_key": primary.event_key,
                "primary_id": primary.id,
                "primary_author": primary.author,
                "article_ids": [primary.id] + merged_ids,
                "merged_ids": merged_ids,
                "merged_summaries": merged_summaries,
                "core_points_deduped": deduped_pts_count,
            }
        )

    return event_groups


def apply_dedupe_rules_with_hits(
    items: list[ArticleResultV2],
    config: dict[str, Any] | None = None,
) -> tuple[list[ArticleResultV2], list[dict[str, Any]], dict[str, Any]]:
    """执行 LN-1 / LN-2 / DD-5 规则并返回 `(cleaned_items, event_groups, dedupe_hits)`。"""
    cfg = config if config is not None else load_report_v2_config()
    d_cfg = cfg.get("dedupe", {})
    max_para = int(d_cfg.get("max_paragraph_chars", 220))
    sim_threshold = float(d_cfg.get("core_point_similarity_threshold", 0.8))
    ref_summary_max = int(d_cfg.get("reference_summary_max_chars", 40))

    ln1_cliche_removed = 0
    ln2_empty_dims_dropped = 0
    ln2_long_paras_split = 0

    def _clean_block(raw_text: str) -> str:
        nonlocal ln1_cliche_removed, ln2_long_paras_split
        if not raw_text:
            return ""
        text = strip_empty_spin_sentences(raw_text)
        after_ln1 = clean_filler_text(text)
        if after_ln1 != text:
            ln1_cliche_removed += 1
        if not after_ln1:
            return ""
        split_text = split_long_paragraph(after_ln1, max_chars=max_para)
        if split_text != after_ln1:
            ln2_long_paras_split += 1
        return split_text

    for item in items:
        if item.summary:
            cleaned_sum = clean_filler_text(item.summary)
            if cleaned_sum != item.summary:
                ln1_cliche_removed += 1
            item.summary = cleaned_sum
            if item.quality_passed:
                item.reference_summary = (
                    item.summary
                    if len(item.summary) <= ref_summary_max
                    else item.summary[: ref_summary_max - 1] + "…"
                )

        if item.core_points:
            cleaned_pts = []
            for pt in item.core_points:
                c = clean_filler_text(pt)
                if c != pt:
                    ln1_cliche_removed += 1
                if c:
                    cleaned_pts.append(c)
            item.core_points = _dedupe_core_points(cleaned_pts, [], sim_threshold)

        # 顶层独立字段 key_risks / outlook 同步走 LN-1 / LN-2
        if item.key_risks:
            if is_empty_spin_text(item.key_risks):
                item.key_risks = ""
                ln2_empty_dims_dropped += 1
            else:
                item.key_risks = _clean_block(item.key_risks)

        if item.outlook:
            if is_empty_spin_text(item.outlook):
                item.outlook = ""
                ln2_empty_dims_dropped += 1
            else:
                item.outlook = _clean_block(item.outlook)

        # deep_analysis 维度清理（不含已提至顶层的 key_risks / outlook）
        cleaned_deep: dict[str, str] = {}
        for dim_key, dim_val in (item.deep_analysis or {}).items():
            if dim_key in {"key_risks", "outlook"}:
                if (
                    dim_key == "key_risks"
                    and not item.key_risks
                    and not is_empty_spin_text(dim_val)
                ):
                    item.key_risks = _clean_block(dim_val)
                elif (
                    dim_key == "outlook"
                    and not item.outlook
                    and not is_empty_spin_text(dim_val)
                ):
                    item.outlook = _clean_block(dim_val)
                continue
            if is_empty_spin_text(dim_val):
                ln2_empty_dims_dropped += 1
                continue
            cleaned_val = _clean_block(dim_val)
            if cleaned_val:
                cleaned_deep[dim_key] = cleaned_val

        item.deep_analysis = cleaned_deep

    event_groups = group_worth_reading_by_event(items, sim_threshold=sim_threshold)
    dedupe_hits = {
        "dd5_event_groups_merged": len(event_groups),
        "dd5_core_points_deduped": sum(
            int(g.get("core_points_deduped", 0)) for g in event_groups
        ),
        "ln1_cliche_removed": ln1_cliche_removed,
        "ln2_empty_dims_dropped": ln2_empty_dims_dropped,
        "ln2_long_paras_split": ln2_long_paras_split,
    }
    return items, event_groups, dedupe_hits


def apply_dedupe_rules(
    items: list[ArticleResultV2],
    config: dict[str, Any] | None = None,
    *,
    return_hits: bool = False,
):
    """在渲染前对所有 `ArticleResultV2` 依次执行 LN-1 / LN-2 / DD-5 规则。

    默认返回 `(cleaned_items, event_groups)` 兼容当前 `generate_report_v2.py`；
    传入 `return_hits=True` 或调用 `apply_dedupe_rules_with_hits` 返回 3 元组
    `(cleaned_items, event_groups, dedupe_hits)`。
    """
    cleaned_items, event_groups, dedupe_hits = apply_dedupe_rules_with_hits(
        items, config=config
    )
    if return_hits:
        return cleaned_items, event_groups, dedupe_hits
    return cleaned_items, event_groups


# ============ 质量指标 metrics 计算（写进 {date}.json） ============

# V2.1 C 指标口径：必需元信息行（必要的溯源 / 数据 / 文末元信息，不计入 meta_line_ratio）
META_REQUIRED_PREFIXES = (
    "- **作者**",
    "- **链接**",
    "- **相关股票**",
    "- **可核数据**",
    "- **长文截断**",
    "- **来源说明**",
    "- **降级**",
    "*报告生成时间",
    "*分析模型",
    "*爬取状态",
    "*新增文章",
)

# V2.1 C 指标口径：冗余元信息行（模板瘦身目标，计入 meta_line_ratio）
META_REDUNDANT_PREFIXES = (
    "- **字数**",
    "- **评分**",
    "- **主题归类**",
)

# 冗余元信息行：`**… 分析：**` / `**总结**：` 整行（与必需行互斥）
META_ANALYSIS_HEADER_RE = r"^\*\*[^\n*]+分析[：:]\*\*\s*$"
META_SUMMARY_LINE_RE = r"^\*\*总结\*\*[：:]"


def _extract_sentences(md_text: str, min_chars: int = 20) -> list[str]:
    """抽取渲染后 Markdown 中长度 >= min_chars 的非表格/非纯链接句子。"""
    sentences: list[str] = []
    for raw_line in md_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(
            ("#", "|", "---", ">", "*报告生成", "*分析模型", "*爬取状态")
        ):
            continue
        # 去掉列表符与 Markdown 链接 URL，仅留可读文本
        text = re.sub(r"^[-*]\s+|^\d+\.\s+", "", line)
        text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
        text = re.sub(r"https?://\S+", "", text)
        text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
        for seg in _SENTENCE_SPLIT_RE.split(text):
            s = seg.strip(" ：:，,；;-·")
            if len(s) >= min_chars:
                sentences.append(s)
    return sentences


def _extract_section(md_text: str, heading_prefix: str) -> str:
    """提取指定标题到下一个同级或更高级标题之间的正文。"""
    lines = md_text.splitlines()
    in_sec = False
    sec_level = heading_prefix.count("#")
    collected: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith(heading_prefix):
            in_sec = True
            continue
        if in_sec:
            m = re.match(r"^(#{1,6})\s+", stripped)
            if m and len(m.group(1)) <= sec_level:
                break
            collected.append(line)
    return "\n".join(collected)


def _field(item: Any, key: str, default: Any = None) -> Any:
    """兼容 ArticleResultV2 对象与 dict 两种入参。"""
    if isinstance(item, dict):
        return item.get(key, default)
    return getattr(item, key, default)


def compute_report_metrics(
    md_text: str,
    items: list[Any],
    llm_stats: dict[str, Any] | None = None,
    *,
    model_name: str = "",
    long_sentence_min_chars: int = 20,
) -> dict[str, Any]:
    """计算 `{date}.json["metrics"]` 全部验收指标（兼容 ArticleResultV2 与 dict 入参）。"""
    md_text = md_text or ""
    non_ws_chars = len(re.sub(r"\s+", "", md_text))
    stats = dict(llm_stats or {})

    if not model_name:
        model_name = str(stats.get("model") or stats.get("model_name") or "").strip()
    if not model_name:
        m_model = re.search(r"\*分析模型：([^*]+)\*", md_text)
        if m_model:
            model_name = m_model.group(1).strip()

    # 1. 逐字重复率 & 重复长句
    sentences = _extract_sentences(md_text, min_chars=long_sentence_min_chars)
    sent_counts = Counter(sentences)
    repeated_sents = {s: c for s, c in sent_counts.items() if c >= 2}
    duplicate_chars = sum(len(s) * (c - 1) for s, c in repeated_sents.items())
    duplicate_char_ratio = (
        round(duplicate_chars / non_ws_chars, 4) if non_ws_chars > 0 else 0.0
    )

    # 2. DD-1: summary 出现次数 & `**总结**：` 行数
    summary_line_count = len(re.findall(r"^\*\*总结\*\*：", md_text, re.MULTILINE))
    valid_summaries = [
        str(_field(i, "summary", "") or "").strip()
        for i in items
        if _field(i, "quality_passed", True)
        and str(_field(i, "summary", "") or "").strip()
        and _field(i, "priority", "") in {"must_read", "worth_reading"}
    ]
    if valid_summaries:
        max_summary_occ = max(md_text.count(s) for s in valid_summaries)
    else:
        max_summary_occ = 0
    detail_section = _extract_section(md_text, "## 四、文章详情")
    detail_summary_occ = (
        sum(detail_section.count(s) for s in valid_summaries) if detail_section else 0
    )

    # 3. DD-2: 头部 `### ⚠️ 风险与机会` 与篇内 `key_risks` 同源计数
    risk_section = _extract_section(md_text, "### ⚠️ 风险与机会")
    risk_bullets = [
        re.sub(r"^[-*]\s+", "", ln).strip()
        for ln in risk_section.splitlines()
        if ln.strip().startswith(("-", "*"))
    ]
    article_risks = []
    for i in items:
        if not _field(i, "quality_passed", True):
            continue
        da = _field(i, "deep_analysis", None) or {}
        kr = str(_field(i, "key_risks", "") or da.get("key_risks", "") or "").strip()
        if kr:
            article_risks.append(kr)

    header_risk_same_source = 0
    for bullet in risk_bullets:
        if bullet == HEADER_RISK_POINTER or "见各篇" in bullet:
            continue
        clean_b = bullet.rstrip("….")
        if len(clean_b) < 12:
            continue
        for ar in article_risks:
            if (
                clean_b in ar
                or difflib.SequenceMatcher(
                    None, clean_b, ar[: len(clean_b) + 40]
                ).ratio()
                > 0.6
            ):
                header_risk_same_source += 1
                break

    # 4. DD-3: 模型名出现次数、`**… 分析：**` 计数、元信息占比（V2.1 C 新口径）
    analysis_header_count = len(
        re.findall(r"^\*\*[^\n*]+分析[：:]\*\*\s*$", md_text, re.MULTILINE)
    )
    model_name_count = md_text.count(model_name) if model_name else 0
    # 新口径：只统计冗余元信息行（字数/评分/主题归类/`**…分析：**`/`**总结**：`/重复模型名），
    # 排除必需行（作者/链接/相关股票/可核数据/长文截断/降级/文末时间·模型·爬取状态·新增文章）。
    non_empty_lines = [ln for ln in md_text.splitlines() if ln.strip()]
    required_lines = 0
    redundant_lines = 0
    for line in non_empty_lines:
        st = line.strip()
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

    # 5. 标题截断率（检查 `#### N. ` 详情标题）
    detail_titles = re.findall(r"^####\s+\d+\.\s+(.+)$", md_text, re.MULTILINE)
    truncated_titles = sum(
        1
        for t in detail_titles
        if t.strip().endswith(("...", "…")) or len(t.strip()) > 60
    )
    title_truncated_ratio = (
        round(truncated_titles / len(detail_titles), 4) if detail_titles else 0.0
    )

    # 6. 必读作者分布 & 题材空转段计数 & 长文截断计数 & 参考有效摘要计数
    must_read_authors: dict[str, int] = dict(
        Counter(
            str(_field(i, "author", ""))
            for i in items
            if _field(i, "priority", "") == "must_read"
        )
    )
    template_empty_dims = len(_EMPTY_SPIN_DETECT_RE.findall(md_text))
    truncated_articles = sum(1 for i in items if _field(i, "truncated", False))
    valid_total = sum(1 for i in items if _field(i, "quality_passed", True))
    truncated_ratio = (
        round(truncated_articles / valid_total, 4) if valid_total > 0 else 0.0
    )

    ref_valid = [
        i
        for i in items
        if _field(i, "priority", "") == "reference"
        and _field(i, "quality_passed", True)
    ]
    ref_valid_with_summary = 0
    for i in ref_valid:
        ref_s = str(_field(i, "reference_summary", "") or "").strip()
        raw_s = str(_field(i, "summary", "") or "").strip()
        if (ref_s and ref_s.rstrip("…") in md_text) or (
            raw_s and raw_s[:20] in md_text
        ):
            ref_valid_with_summary += 1
    ref_render_ratio = (
        round(ref_valid_with_summary / len(ref_valid), 4) if ref_valid else 1.0
    )

    tokens_in = int(stats.get("tokens_in") or stats.get("input_tokens") or 0)
    tokens_out = int(stats.get("tokens_out") or stats.get("output_tokens") or 0)
    llm_calls = int(stats.get("llm_calls") or stats.get("total_calls") or 0)

    return {
        "duplicate_char_ratio": duplicate_char_ratio,
        "repeated_long_sentences": len(repeated_sents),
        "summary_occurrences": max_summary_occ,
        "summary_line_count": summary_line_count,
        "detail_summary_occurrences": detail_summary_occ,
        "header_risk_same_source": header_risk_same_source,
        "head_risk_same_source_count": header_risk_same_source,
        "model_name_count": model_name_count,
        "analysis_header_count": analysis_header_count,
        "title_truncated_count": truncated_titles,
        "title_truncated_ratio": title_truncated_ratio,
        "meta_line_ratio": meta_line_ratio,
        "meta_required_ratio": meta_required_ratio,
        "must_read_authors": must_read_authors,
        "template_empty_dims": template_empty_dims,
        "truncated_articles": truncated_articles,
        "truncated_ratio": truncated_ratio,
        "truncated_article_ratio": truncated_ratio,
        "reference_valid_total": len(ref_valid),
        "reference_valid_count": len(ref_valid),
        "reference_valid_with_summary": ref_valid_with_summary,
        "reference_summary_rendered_count": ref_valid_with_summary,
        "reference_summary_render_ratio": ref_render_ratio,
        "llm_calls": llm_calls,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_in + tokens_out,
    }
