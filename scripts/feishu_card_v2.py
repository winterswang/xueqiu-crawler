#!/usr/bin/env python3
"""价值投资日报 V2.0 — 飞书交互卡片构造器与校验器（T3-2）.

特性：
- 生成双载荷 `{date}.card.json`（`schema_version: "2.0"`）：
  - `card_payload`: 严格遵循飞书 Card 2.0 规范（`schema: "2.0"`、`body.elements`、
    `column_set` 统计卡、`button.behaviors` 跳转）；**不含反馈按钮（Q3=A）**。
  - `card_payload_v1`: Card 1.0 兼容回退体，供 wrapper 在 Card 2.0 发送异常时原地降级。
  - `summary_text`: 纯 Markdown 文本回退摘要（≤3500 字符）。
- 严格字符预算控制：总展示文本 ≤3500 字符（默认上限 3200 留安全余量）。
- 本机 HTML（W-04 / T-03）：由 `html_button_enabled`（环境变量 `CARD_HTML_FILE_BUTTON`，
  默认 `"0"` 保守关闭）控制：关闭时仅放 IMA 主按钮、卡片底部灰色小字展示本机 HTML 路径；
  开启时增加并列 `file://` 跳转按钮。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from urllib.parse import quote

MAX_CARD_TEXT_CHARS = 3500
_SAFE_TEXT_BUDGET = 3200


def is_html_file_button_enabled(env: dict[str, str] | None = None) -> bool:
    """检查 `CARD_HTML_FILE_BUTTON` 开关（T-03 保守默认关闭）。"""
    source = os.environ if env is None else env
    val = str(source.get("CARD_HTML_FILE_BUTTON", "0")).strip().lower()
    return val in ("1", "true", "on", "yes")


def _truncate(text: str, limit: int) -> str:
    text = (text or "").strip()
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    if limit <= 1:
        return text[:limit]
    return text[: limit - 1].rstrip() + "…"


def _to_file_url(local_path: str) -> str:
    if not local_path:
        return ""
    resolved = str(Path(local_path))
    if not resolved.startswith("/"):
        resolved = "/" + resolved
    return "file://" + quote(resolved, safe="/:@-._~")


def _format_must_read_lines(
    must_read_items: list[dict[str, str]],
    *,
    no_must_read_reason: str = "",
    max_items: int = 3,
) -> list[str]:
    if not must_read_items:
        reason = no_must_read_reason.strip()
        if reason:
            return [f"今日无必读文章（{reason}）"]
        return ["今日无必读文章"]
    lines: list[str] = []
    for idx, item in enumerate(must_read_items[:max_items], 1):
        title = _truncate(item.get("title", ""), 60)
        summary = _truncate(item.get("summary", ""), 60)
        author = item.get("author", "").strip()
        prefix = f"{idx}. **{title}**"
        if author:
            prefix += f"（{author}）"
        if summary:
            lines.append(f"{prefix}\n   {summary}")
        else:
            lines.append(prefix)
    return lines


def _build_summary_text(
    *,
    date: str,
    hot_topics: str,
    must_read_items: list[dict[str, str]],
    stats: dict[str, Any],
    ima_note_url: str,
    local_html_path: str,
    no_must_read_reason: str = "",
) -> str:
    lines: list[str] = [
        f"📊 **价值投资日报 - {date}**",
        "",
        "📰 **今日热点**",
        _truncate(hot_topics, 450),
        "",
        f"🔴 **必读文章（{stats.get('must_read', len(must_read_items))}篇）**",
    ]
    lines.extend(
        _format_must_read_lines(
            must_read_items, no_must_read_reason=no_must_read_reason
        )
    )
    coverage = stats.get("coverage", "")
    cutoff = stats.get("data_cutoff", "")
    stat_parts = [
        f"🔴 必读 {stats.get('must_read', 0)}",
        f"🟡 值得关注 {stats.get('worth_reading', 0)}",
        f"🔵 参考 {stats.get('reference', 0)}",
    ]
    if coverage:
        stat_parts.append(f"覆盖 {coverage}")
    if cutoff:
        stat_parts.append(f"截至 {cutoff}")
    lines.append("")
    lines.append("📊 统计：" + " | ".join(stat_parts))
    if stats.get("has_gap") and stats.get("gap_detail"):
        lines.append(f"⚠️ 缺片：{_truncate(str(stats['gap_detail']), 120)}")
    if ima_note_url:
        lines.append("")
        lines.append(f"📄 查看完整日报：{ima_note_url}")
    if local_html_path:
        lines.append(f"🖥 本机 HTML 折叠版：{local_html_path}")
    return _truncate("\n".join(lines), MAX_CARD_TEXT_CHARS)


def _open_url_behavior(url: str) -> list[dict[str, Any]]:
    return [
        {
            "type": "open_url",
            "default_url": url,
            "pc_url": url,
            "ios_url": url,
            "android_url": url,
        }
    ]


def _build_card_2_0(
    *,
    date: str,
    title: str,
    color: str,
    hot_topics: str,
    must_read_items: list[dict[str, str]],
    stats: dict[str, Any],
    ima_note_url: str,
    local_html_path: str,
    local_html_url: str,
    html_button_enabled: bool,
    no_must_read_reason: str = "",
) -> dict[str, Any]:
    coverage = str(stats.get("coverage") or "").strip()
    cutoff = str(stats.get("data_cutoff") or "").strip()
    sub_parts = [
        p
        for p in (
            f"覆盖 {coverage}" if coverage else "",
            f"数据截至 {cutoff}" if cutoff else "",
        )
        if p
    ]
    subtitle = " · ".join(sub_parts) or f"价值投资观点简报 · {date}"

    elements: list[dict[str, Any]] = []

    # 1. 今日热点 / 要点块（主焦点）
    hot_md = "**📰 今日热点**\n" + _truncate(hot_topics, 500)
    elements.append({"tag": "markdown", "content": hot_md})

    # 2. 必读文章块（≤3 篇）
    must_count = int(stats.get("must_read", len(must_read_items)))
    must_lines = _format_must_read_lines(
        must_read_items, no_must_read_reason=no_must_read_reason, max_items=3
    )
    must_md = f"**🔴 必读（{must_count} 篇）**\n" + "\n".join(must_lines)
    elements.append({"tag": "markdown", "content": _truncate(must_md, 1100)})

    # 3. 统计指标分栏（视觉结构块，满足 Card 2.0 分组与层级规范）
    stat_columns = [
        {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "vertical_align": "center",
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>🔴 必读</font>\n**{int(stats.get('must_read', 0))}** 篇",
                }
            ],
        },
        {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "vertical_align": "center",
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>🟡 值得关注</font>\n**{int(stats.get('worth_reading', 0))}** 篇",
                }
            ],
        },
        {
            "tag": "column",
            "width": "weighted",
            "weight": 1,
            "vertical_align": "center",
            "elements": [
                {
                    "tag": "markdown",
                    "content": f"<font color='grey'>🔵 参考</font>\n**{int(stats.get('reference', 0))}** 篇",
                }
            ],
        },
    ]
    elements.append(
        {
            "tag": "column_set",
            "flex_mode": "none",
            "background_style": "grey",
            "horizontal_spacing": "small",
            "columns": stat_columns,
        }
    )

    # 缺片告警行（仅缺片时展示）
    if stats.get("has_gap"):
        gap_detail = _truncate(
            str(stats.get("gap_detail") or "部分账号未成功采集"), 140
        )
        elements.append(
            {
                "tag": "markdown",
                "content": f"<font color='red'>⚠️ 缺片提醒：{gap_detail}</font>",
            }
        )

    # 4. 操作按钮（无反馈按钮，Q3=A）
    has_ima = bool(ima_note_url)
    has_html_btn = bool(html_button_enabled and local_html_url)

    if has_ima and has_html_btn:
        elements.append(
            {
                "tag": "column_set",
                "flex_mode": "bisect",
                "horizontal_spacing": "small",
                "columns": [
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [
                            {
                                "tag": "button",
                                "text": {
                                    "tag": "plain_text",
                                    "content": "📄 完整日报（IMA）",
                                },
                                "type": "primary_filled",
                                "width": "fill",
                                "behaviors": _open_url_behavior(ima_note_url),
                            }
                        ],
                    },
                    {
                        "tag": "column",
                        "width": "weighted",
                        "weight": 1,
                        "elements": [
                            {
                                "tag": "button",
                                "text": {
                                    "tag": "plain_text",
                                    "content": "🖥 本机 HTML（折叠版）",
                                },
                                "type": "default",
                                "width": "fill",
                                "behaviors": _open_url_behavior(local_html_url),
                            }
                        ],
                    },
                ],
            }
        )
    elif has_ima:
        elements.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "📄 完整日报（IMA）"},
                "type": "primary_filled",
                "width": "fill",
                "behaviors": _open_url_behavior(ima_note_url),
            }
        )
    elif has_html_btn:
        elements.append(
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": "🖥 本机 HTML（折叠版）"},
                "type": "primary_filled",
                "width": "fill",
                "behaviors": _open_url_behavior(local_html_url),
            }
        )

    # 5. 本机 HTML 路径提示（T-03 保守回退：正文小字写路径）
    if local_html_path and not has_html_btn:
        elements.append(
            {
                "tag": "markdown",
                "text_size": "notation",
                "content": f"<font color='grey'>🖥 本机折叠版：`{local_html_path}`</font>",
            }
        )

    header: dict[str, Any] = {
        "title": {"tag": "plain_text", "content": title},
        "subtitle": {"tag": "plain_text", "content": subtitle},
        "template": color,
    }
    if stats.get("has_gap"):
        header["text_tag_list"] = [
            {
                "tag": "text_tag",
                "text": {"tag": "plain_text", "content": "有缺片"},
                "color": "orange",
            }
        ]

    return {
        "schema": "2.0",
        "config": {
            "update_multi": True,
            "width_mode": "default",
            "enable_forward": True,
        },
        "header": header,
        "body": {
            "direction": "vertical",
            "vertical_spacing": "medium",
            "padding": "12px 12px 16px 12px",
            "elements": elements,
        },
    }


def _build_card_1_0(
    *,
    title: str,
    color: str,
    summary_text: str,
    ima_note_url: str,
) -> dict[str, Any]:
    """Card 1.0 兼容回退体（不含 file:// 按钮，零协议兼容风险）。"""
    elements: list[dict[str, Any]] = [
        {"tag": "markdown", "content": _truncate(summary_text, _SAFE_TEXT_BUDGET)}
    ]
    if ima_note_url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {
                            "tag": "plain_text",
                            "content": "📄 完整日报（IMA）",
                        },
                        "type": "primary",
                        "url": ima_note_url,
                    }
                ],
            }
        )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title},
            "template": color,
        },
        "elements": elements,
    }


def collect_card_text_length(payload: dict[str, Any]) -> int:
    """递归统计卡片 JSON 中所有展示文本（markdown / plain_text）的字符总数。"""
    total = 0

    def _walk(node: Any) -> None:
        nonlocal total
        if isinstance(node, dict):
            tag = node.get("tag")
            if tag in ("markdown", "plain_text", "lark_md") and isinstance(
                node.get("content"), str
            ):
                total += len(node["content"])
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for item in node:
                _walk(item)

    _walk(payload)
    return total


def build_card_document(
    *,
    date: str,
    hot_topics: str,
    hot_mode: str,
    must_read_items: list[dict[str, str]],
    stats: dict[str, Any],
    ima_note_url: str = "",
    local_html_path: str = "",
    html_button_enabled: bool | None = None,
    no_must_read_reason: str = "",
    status: str = "ok",
    color: str = "blue",
) -> dict[str, Any]:
    """构造完整的 `{date}.card.json` 文档（含 Card 2.0 + Card 1.0 双载荷）。"""
    if html_button_enabled is None:
        html_button_enabled = is_html_file_button_enabled()

    title = f"📊 价值投资日报 - {date}"
    local_html_url = _to_file_url(local_html_path) if local_html_path else ""

    norm_stats = {
        "must_read": int(stats.get("must_read", len(must_read_items))),
        "worth_reading": int(stats.get("worth_reading", 0)),
        "market_news": int(stats.get("market_news", 0)),
        "reference": int(stats.get("reference", 0)),
        "coverage": str(stats.get("coverage") or ""),
        "data_cutoff": str(stats.get("data_cutoff") or ""),
        "has_gap": bool(stats.get("has_gap", False)),
        "gap_detail": str(stats.get("gap_detail") or ""),
    }

    summary_text = _build_summary_text(
        date=date,
        hot_topics=hot_topics,
        must_read_items=must_read_items,
        stats=norm_stats,
        ima_note_url=ima_note_url,
        local_html_path=local_html_path,
        no_must_read_reason=no_must_read_reason,
    )

    card_2 = _build_card_2_0(
        date=date,
        title=title,
        color=color,
        hot_topics=hot_topics,
        must_read_items=must_read_items,
        stats=norm_stats,
        ima_note_url=ima_note_url,
        local_html_path=local_html_path,
        local_html_url=local_html_url,
        html_button_enabled=html_button_enabled,
        no_must_read_reason=no_must_read_reason,
    )

    # 若极端情况下总字符仍超上限，收紧 hot_topics 与 summary_text 重建
    if collect_card_text_length(card_2) > MAX_CARD_TEXT_CHARS:
        short_hot = _truncate(hot_topics, 220)
        summary_text = _truncate(summary_text, 2800)
        card_2 = _build_card_2_0(
            date=date,
            title=title,
            color=color,
            hot_topics=short_hot,
            must_read_items=must_read_items[:2],
            stats=norm_stats,
            ima_note_url=ima_note_url,
            local_html_path=local_html_path,
            local_html_url=local_html_url,
            html_button_enabled=html_button_enabled,
            no_must_read_reason=no_must_read_reason,
        )

    card_1 = _build_card_1_0(
        title=title,
        color=color,
        summary_text=summary_text,
        ima_note_url=ima_note_url,
    )

    return {
        "schema_version": "2.0",
        "date": date,
        "card_version": "2.0",
        "status": status,
        "title": title,
        "color": color,
        "hot_mode": hot_mode,
        "hot_topics": _truncate(hot_topics, 600),
        "stats": norm_stats,
        "links": {
            "ima_note_url": ima_note_url,
            "local_html_path": local_html_path,
            "local_html_url": local_html_url,
            "html_button_enabled": bool(html_button_enabled and local_html_url),
        },
        "summary_text": summary_text,
        "card_payload": card_2,
        "card_payload_v1": card_1,
    }


def validate_card_document(doc: dict[str, Any]) -> list[str]:
    """校验 `{date}.card.json` 结构、长度上限与 Q3=A / T-03 约束，返回错误列表。"""
    errors: list[str] = []
    if doc.get("schema_version") != "2.0":
        errors.append(f"schema_version 应为 '2.0'，实际: {doc.get('schema_version')!r}")
    if not doc.get("date"):
        errors.append("缺少 date 字段")
    if doc.get("hot_mode") not in ("llm", "fallback"):
        errors.append(f"hot_mode 非法: {doc.get('hot_mode')!r}")

    summary_text = doc.get("summary_text", "")
    if not isinstance(summary_text, str) or not summary_text.strip():
        errors.append("summary_text 不能为空")
    elif len(summary_text) > MAX_CARD_TEXT_CHARS:
        errors.append(f"summary_text 超长: {len(summary_text)} > {MAX_CARD_TEXT_CHARS}")

    card2 = doc.get("card_payload")
    if not isinstance(card2, dict):
        errors.append("缺少 card_payload")
    else:
        if card2.get("schema") != "2.0":
            errors.append("card_payload.schema 必须为 '2.0'")
        body = card2.get("body")
        elements = body.get("elements") if isinstance(body, dict) else None
        if not isinstance(elements, list) or not elements:
            errors.append("card_payload.body.elements 必须为非空列表")
        text_len = collect_card_text_length(card2)
        if text_len > MAX_CARD_TEXT_CHARS:
            errors.append(
                f"card_payload 展示文本超长: {text_len} > {MAX_CARD_TEXT_CHARS}"
            )
        # 递归检查：无 callback 反馈按钮（Q3=A）；未开开关时无 file:// 按钮
        html_btn_enabled = bool(
            (doc.get("links") or {}).get("html_button_enabled", False)
        )

        def _check_node(node: Any) -> None:
            if isinstance(node, dict):
                if node.get("tag") == "button":
                    for beh in node.get("behaviors") or []:
                        btype = beh.get("type")
                        if btype == "callback":
                            errors.append("不允许包含 callback 反馈按钮（Q3=A）")
                        if btype == "open_url":
                            url = str(beh.get("default_url") or "")
                            if not url:
                                errors.append("open_url 按钮缺少 default_url")
                            if url.startswith("file://") and not html_btn_enabled:
                                errors.append(
                                    "html_button_enabled=False 时禁止 file:// 按钮"
                                )
                for v in node.values():
                    _check_node(v)
            elif isinstance(node, list):
                for item in node:
                    _check_node(item)

        _check_node(card2)

    card1 = doc.get("card_payload_v1")
    if not isinstance(card1, dict):
        errors.append("缺少 card_payload_v1")
    else:
        if "schema" in card1:
            errors.append("card_payload_v1 不应包含 schema 字段")
        if not isinstance(card1.get("elements"), list) or not card1["elements"]:
            errors.append("card_payload_v1.elements 必须为非空列表")
        v1_len = collect_card_text_length(card1)
        if v1_len > MAX_CARD_TEXT_CHARS:
            errors.append(
                f"card_payload_v1 展示文本超长: {v1_len} > {MAX_CARD_TEXT_CHARS}"
            )

    return errors
