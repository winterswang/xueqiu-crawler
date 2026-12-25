#!/usr/bin/env python3
"""价值投资日报 V2.0 — 单文件自包含 HTML 加强版渲染器（T3-1, Q4=C）.

特性（零外部依赖、纯 Python 标准库、零外链资源）：
- 输入符合 C-1…C-10 契约的 V2 Markdown（亦兼容 V1 日报回放），可选接收 `{date}.json` sidecar meta。
- Sticky 顶栏：日期、覆盖摘要、阅读时长（按 400 字/分钟估算）。
- 目录导航（TOC）：桌面端左侧 sticky 目录树 + 移动端顶部折叠目录。
- `<details>` 最小折叠：必读默认展开；值得关注文章展开但深度评价默认折叠；参考与附录默认折叠。
- Q4=C 加强项：实时搜索（标题/正文过滤 + `<mark>` 高亮 + 自动展开命中折叠块）、
  亮/暗双色切换（暗色沿用工作台 `日报归档.html` 色系）、三档字号切换（14/16/18px）、
  一键展开/折叠深度、`@media print` 打印优化（隐藏控件并自动展开全部折叠块）。
- 所有外链自动 `target="_blank" rel="noopener noreferrer"`；支持 `REPORT_V2_HTML=0` 开关关闭生成。
"""

from __future__ import annotations

import html
import math
import os
import re
from pathlib import Path
from typing import Any

# ── 正则常量 ─────────────────────────────────────────────────────────────

_RE_H1 = re.compile(r"^#\s+(.+?)\s*$")
_RE_H2 = re.compile(r"^##\s+(.+?)\s*$")
_RE_H3 = re.compile(r"^###\s+(.+?)\s*$")
_RE_H4 = re.compile(r"^####\s+(.+?)\s*$")
_RE_HR = re.compile(r"^\s*[-*_]{3,}\s*$")
_RE_UL = re.compile(r"^(\s*)[-*+]\s+(.+)$")
_RE_OL = re.compile(r"^(\s*)(\d+)\.\s+(.+)$")
_RE_TABLE_SEP = re.compile(r"^\s*\|?[\s:-]+\|[\s|:-]*$")
_RE_ARTICLE_NUM = re.compile(r"^(?:\d+\.\s+|事件卡\s*\d+)")
_RE_DEEP_EVAL_HEADER = re.compile(r"^\*\*深度评价(?:（[^）]*）)?[:：]?\*\*\s*$")
_RE_SUMMARY_LINE = re.compile(r"^\*\*总结\*\*[:：]")

# 行内 Markdown 替换
_RE_INLINE_CODE = re.compile(r"`([^`]+)`")
_RE_MD_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_RE_BARE_URL = re.compile(r"(?<!href=\")(?<!\">)(https?://[^\s<>()]+)")
_RE_BOLD = re.compile(r"\*\*(.+?)\*\*")
_RE_ITALIC = re.compile(r"(?<!\*)\*(?!\*)([^*]+?)(?<!\*)\*(?!\*)")

# 纯文本估算字数（去除 URL 与 Markdown 符号）
_RE_STRIP_URL = re.compile(r"https?://\S+")
_RE_STRIP_MD = re.compile(r"[#>*`|_\[\]()\-]+")


def is_html_export_enabled(env: dict[str, str] | None = None) -> bool:
    """检查 `REPORT_V2_HTML` 开关（默认开启，0/false/off 关闭）。"""
    source = os.environ if env is None else env
    val = str(source.get("REPORT_V2_HTML", "1")).strip().lower()
    return val not in ("0", "false", "off", "no")


def estimate_reading_stats(md_text: str, chars_per_min: int = 400) -> tuple[int, int]:
    """估算阅读字数与阅读时长（分钟）。

    返回 `(effective_chars, minutes)`，至少 1 分钟。
    """
    cleaned = _RE_STRIP_URL.sub("", md_text)
    cleaned = _RE_STRIP_MD.sub(" ", cleaned)
    effective_chars = len(re.sub(r"\s+", "", cleaned))
    minutes = max(1, math.ceil(effective_chars / max(1, chars_per_min)))
    return effective_chars, minutes


def _slugify(text: str, counter: dict[str, int]) -> str:
    """生成稳定、无特殊字符的 HTML 锚点 ID。"""
    plain = re.sub(r"[^\w\u4e00-\u9fff]+", "-", text.strip()).strip("-").lower()
    base = f"sec-{plain[:40]}" if plain else "sec"
    idx = counter.get(base, 0) + 1
    counter[base] = idx
    return base if idx == 1 else f"{base}-{idx}"


def _render_inline(raw: str) -> str:
    """将单行文本安全转义并渲染行内 Markdown（链接、加粗、斜体、行内代码）。"""
    # 先用占位符保护行内代码与链接，避免内部符号被加粗/斜体误匹配
    placeholders: list[str] = []

    def _stash(fragment: str) -> str:
        token = f"\x00PH{len(placeholders)}\x00"
        placeholders.append(fragment)
        return token

    escaped = html.escape(raw, quote=True)

    # 1. 行内代码
    def _code_repl(m: re.Match[str]) -> str:
        return _stash(f"<code>{m.group(1)}</code>")

    escaped = _RE_INLINE_CODE.sub(_code_repl, escaped)

    # 2. Markdown 链接 [text](url)
    def _link_repl(m: re.Match[str]) -> str:
        label = m.group(1)
        href = m.group(2)
        if href.startswith("#"):
            return _stash(f'<a href="{href}">{label}</a>')
        if href.startswith(("http://", "https://")):
            return _stash(
                f'<a href="{href}" target="_blank" rel="noopener noreferrer">{label}</a>'
            )
        return _stash(f'<a href="{href}">{label}</a>')

    escaped = _RE_MD_LINK.sub(_link_repl, escaped)

    # 3. 裸露 HTTP(S) URL
    def _bare_url_repl(m: re.Match[str]) -> str:
        url = m.group(1)
        trailing = ""
        while url and url[-1] in ".,;:)）】，。；":
            trailing = url[-1] + trailing
            url = url[:-1]
        if not url:
            return m.group(0)
        return (
            _stash(
                f'<a href="{url}" target="_blank" rel="noopener noreferrer">{url}</a>'
            )
            + trailing
        )

    escaped = _RE_BARE_URL.sub(_bare_url_repl, escaped)

    # 4. 加粗与斜体
    escaped = _RE_BOLD.sub(r"<strong>\1</strong>", escaped)
    escaped = _RE_ITALIC.sub(r"<em>\1</em>", escaped)

    # 5. 还原占位符
    for idx, frag in enumerate(placeholders):
        escaped = escaped.replace(f"\x00PH{idx}\x00", frag)

    return escaped


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def _render_blocks(lines: list[str]) -> str:
    """将不含章节/文章分割语义的普通 Markdown 行列表转为 HTML 块。"""
    out: list[str] = []
    i = 0
    n = len(lines)

    while i < n:
        line = lines[i]
        stripped = line.strip()

        if not stripped:
            i += 1
            continue

        if _RE_HR.match(line):
            out.append("<hr>")
            i += 1
            continue

        # Blockquote（连续 `>` 行合并）
        if stripped.startswith(">"):
            bq_lines: list[str] = []
            while i < n and lines[i].strip().startswith(">"):
                content = lines[i].strip()[1:].strip()
                if content:
                    bq_lines.append(_render_inline(content))
                i += 1
            joined = "<br>".join(bq_lines)
            cls = (
                "callout callout-warn"
                if "缺片" in joined or "⚠️" in joined
                else "callout"
            )
            out.append(f'<blockquote class="{cls}">{joined}</blockquote>')
            continue

        # GFM Table
        if "|" in line and i + 1 < n and _RE_TABLE_SEP.match(lines[i + 1]):
            headers = _split_table_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and lines[i].strip() and "|" in lines[i]:
                rows.append(_split_table_row(lines[i]))
                i += 1
            thead = "".join(f"<th>{_render_inline(h)}</th>" for h in headers)
            tbody_rows = []
            for row in rows:
                cells = "".join(f"<td>{_render_inline(c)}</td>" for c in row)
                tbody_rows.append(f"<tr>{cells}</tr>")
            out.append(
                '<div class="table-wrap"><table>'
                f"<thead><tr>{thead}</tr></thead>"
                f"<tbody>{''.join(tbody_rows)}</tbody>"
                "</table></div>"
            )
            continue

        # 无序列表（支持缩进二级子项）
        if _RE_UL.match(line):
            items: list[str] = []
            while i < n:
                m_ul = _RE_UL.match(lines[i])
                if not m_ul:
                    break
                indent = len(m_ul.group(1))
                item_html = _render_inline(m_ul.group(2).strip())
                if indent >= 2 and items:
                    items[-1] += f'<div class="sub-item">{item_html}</div>'
                else:
                    items.append(item_html)
                i += 1
            li_html = "".join(f'<li class="searchable-item">{it}</li>' for it in items)
            out.append(f"<ul>{li_html}</ul>")
            continue

        # 有序列表（支持其下缩进的 `- ` 备注行，如参考段里的 `⚠️ 正文为空`）
        if _RE_OL.match(line):
            items = []
            while i < n:
                m_ol = _RE_OL.match(lines[i])
                if m_ol:
                    items.append(_render_inline(m_ol.group(3).strip()))
                    i += 1
                    # 吸收紧随其后的缩进子项
                    while i < n:
                        m_sub = _RE_UL.match(lines[i])
                        if m_sub and len(m_sub.group(1)) >= 2 and items:
                            items[-1] += (
                                f'<div class="sub-item">{_render_inline(m_sub.group(2).strip())}</div>'
                            )
                            i += 1
                        else:
                            break
                else:
                    break
            li_html = "".join(f'<li class="searchable-item">{it}</li>' for it in items)
            out.append(f"<ol>{li_html}</ol>")
            continue

        # H4 非文章分类小标（如旧报告的 `#### 🚀 科技/AI/互联网（3篇）`）
        m_h4 = _RE_H4.match(line)
        if m_h4:
            out.append(f'<h4 class="topic-group">{_render_inline(m_h4.group(1))}</h4>')
            i += 1
            continue

        # 段落（合并连续普通文本行）
        para_lines: list[str] = []
        while i < n:
            cur = lines[i]
            cur_s = cur.strip()
            if (
                not cur_s
                or cur_s.startswith(">")
                or _RE_HR.match(cur)
                or _RE_UL.match(cur)
                or _RE_OL.match(cur)
                or _RE_H4.match(cur)
                or ("|" in cur and i + 1 < n and _RE_TABLE_SEP.match(lines[i + 1]))
            ):
                break
            para_lines.append(_render_inline(cur_s))
            i += 1
        if para_lines:
            out.append(f"<p>{'<br>'.join(para_lines)}</p>")

    return "\n".join(out)


def _extract_article_meta_badge(body_lines: list[str]) -> str:
    """从文章首部元数据行提取作者/股票简短徽章，用于折叠摘要条。"""
    author = ""
    stocks = ""
    for line in body_lines[:10]:
        s = line.strip()
        m_a = re.search(r"\*\*作者\*\*[:：]\s*([^·\n]+)", s)
        if m_a and not author:
            author = m_a.group(1).strip()
        m_s = re.search(r"\*\*相关股票\*\*[:：]\s*(.+)", s)
        if m_s and not stocks:
            stocks = m_s.group(1).strip()
    parts: list[str] = []
    if author:
        parts.append(f'<span class="badge badge-author">{html.escape(author)}</span>')
    if stocks:
        short_stocks = stocks if len(stocks) <= 36 else stocks[:35] + "…"
        parts.append(
            f'<span class="badge badge-stock">{html.escape(short_stocks)}</span>'
        )
    return "".join(parts)


def _render_article_card(
    title_raw: str,
    body_lines: list[str],
    *,
    priority: str,
    anchor_id: str,
) -> str:
    """渲染单篇文章卡片（必读全展开；值得关注/市场资讯把深度评价折进 `<details>`）。"""
    badge_html = _extract_article_meta_badge(body_lines)
    title_html = _render_inline(title_raw)

    # 切分「深度评价」段以便在非必读卡片中折叠
    deep_start: int | None = None
    deep_end: int = len(body_lines)
    for idx, line in enumerate(body_lines):
        s = line.strip()
        if deep_start is None and _RE_DEEP_EVAL_HEADER.match(s):
            deep_start = idx
        elif deep_start is not None and (
            _RE_SUMMARY_LINE.match(s) or _RE_HR.match(line)
        ):
            deep_end = idx
            break

    fold_deep = priority != "must_read" and deep_start is not None

    if fold_deep and deep_start is not None:
        before_html = _render_blocks(body_lines[:deep_start])
        deep_inner = _render_blocks(body_lines[deep_start + 1 : deep_end])
        after_html = _render_blocks(body_lines[deep_end:])
        deep_block = (
            '<details class="deep-eval" data-default-open="false">'
            '<summary class="deep-eval-summary">📖 展开深度评价（价值投资视角）</summary>'
            f'<div class="deep-eval-body">{deep_inner}</div>'
            "</details>"
        )
        inner_html = f"{before_html}\n{deep_block}\n{after_html}"
    else:
        inner_html = _render_blocks(body_lines)

    priority_cls = f"priority-{priority.replace('_', '-')}"
    return (
        f'<details open class="article-card {priority_cls} searchable-block" '
        f'id="{anchor_id}" data-default-open="true" data-priority="{priority}">'
        f'<summary class="article-summary">'
        f'<span class="article-title">{title_html}</span>'
        f'<span class="article-badges">{badge_html}</span>'
        f"</summary>"
        f'<div class="article-body">{inner_html}</div>'
        f"</details>"
    )


def _priority_of_h3(title: str) -> str | None:
    if "必读" in title:
        return "must_read"
    if "值得关注" in title:
        return "worth_reading"
    if "市场资讯" in title:
        return "market_news"
    if "参考" in title:
        return "reference"
    return None


def _render_h3_block(
    h3_title: str,
    lines: list[str],
    *,
    toc: list[dict[str, Any]],
    slug_counter: dict[str, int],
) -> str:
    """渲染 H3 区块（必读/值得关注/市场资讯/参考/速览子节）。"""
    h3_id = _slugify(h3_title, slug_counter)
    priority = _priority_of_h3(h3_title)

    # 🔵 参考：整体默认折叠
    if priority == "reference":
        ref_count = sum(1 for ln in lines if _RE_OL.match(ln) or _RE_UL.match(ln))
        # 去掉缩进子项的重复计数
        top_count = sum(
            1
            for ln in lines
            if _RE_OL.match(ln) or (bool(_RE_UL.match(ln)) and not ln.startswith("  "))
        )
        count = top_count or ref_count
        label = f"{h3_title}（{count} 篇）" if count else h3_title
        toc.append({"id": h3_id, "label": label, "level": 3, "priority": "reference"})
        inner = _render_blocks(lines)
        return (
            f'<details class="section-fold priority-reference" id="{h3_id}" '
            'data-default-open="false">'
            f'<summary class="section-fold-summary">{_render_inline(label)}</summary>'
            f'<div class="section-fold-body">{inner}</div>'
            "</details>"
        )

    # 必读 / 值得关注 / 市场资讯：按 `#### N.` 或 `#### 事件卡` 切分为文章卡片
    if priority in ("must_read", "worth_reading", "market_news"):
        toc.append({"id": h3_id, "label": h3_title, "level": 3, "priority": priority})
        chunks: list[str] = [
            f'<h3 id="{h3_id}" class="priority-heading">{_render_inline(h3_title)}</h3>'
        ]
        buf: list[str] = []
        current_article_title: str | None = None
        current_article_lines: list[str] = []

        def _flush_article() -> None:
            nonlocal current_article_title, current_article_lines
            if current_article_title is None:
                return
            art_id = _slugify(current_article_title, slug_counter)
            short_toc = (
                current_article_title
                if len(current_article_title) <= 34
                else current_article_title[:33] + "…"
            )
            toc.append(
                {"id": art_id, "label": short_toc, "level": 4, "priority": priority}
            )
            chunks.append(
                _render_article_card(
                    current_article_title,
                    current_article_lines,
                    priority=priority,
                    anchor_id=art_id,
                )
            )
            current_article_title = None
            current_article_lines = []

        for ln in lines:
            m_h4 = _RE_H4.match(ln)
            if m_h4:
                h4_text = m_h4.group(1).strip()
                if _RE_ARTICLE_NUM.match(h4_text):
                    if buf:
                        chunks.append(_render_blocks(buf))
                        buf = []
                    _flush_article()
                    current_article_title = h4_text
                    current_article_lines = []
                else:
                    # 分类子标（如 `#### 🚀 科技/AI/互联网（3篇）`）
                    _flush_article()
                    if buf:
                        chunks.append(_render_blocks(buf))
                        buf = []
                    chunks.append(
                        f'<h4 class="topic-group">{_render_inline(h4_text)}</h4>'
                    )
            else:
                if current_article_title is not None:
                    current_article_lines.append(ln)
                else:
                    buf.append(ln)

        _flush_article()
        if buf:
            chunks.append(_render_blocks(buf))
        return "\n".join(chunks)

    # 其他 H3（如 `### 🔴 核心观点`、`### ⚠️ 风险与机会`）
    toc.append({"id": h3_id, "label": h3_title, "level": 3, "priority": "other"})
    return (
        f'<div class="sub-section" id="{h3_id}">'
        f"<h3>{_render_inline(h3_title)}</h3>"
        f"{_render_blocks(lines)}"
        "</div>"
    )


def _extract_coverage_summary(md_text: str, meta: dict[str, Any] | None) -> str:
    """提取顶栏展示的覆盖摘要短句。"""
    if meta:
        cov = meta.get("coverage")
        if isinstance(cov, dict):
            total = cov.get("enabled_accounts") or cov.get("total_users")
            ok = cov.get("successful")
            failed = cov.get("failed", 0)
            if total is not None and ok is not None:
                gap = f" · 缺片 {failed}" if failed else ""
                return f"覆盖 {ok}/{total}{gap}"
        counts = meta.get("counts")
        if isinstance(counts, dict) and "must_read" in counts:
            return (
                f"必读 {counts.get('must_read', 0)} · "
                f"值得关注 {counts.get('worth_reading', 0)} · "
                f"参考 {counts.get('reference', 0)}"
            )
    for line in md_text.splitlines()[:25]:
        if "覆盖声明" in line:
            cleaned = re.sub(r"^[>\s*]+", "", line)
            cleaned = cleaned.replace("**", "")
            return cleaned[:64] + ("…" if len(cleaned) > 64 else "")
    return ""


def _parse_document(
    md_text: str,
    *,
    date: str,
    meta: dict[str, Any] | None,
) -> tuple[str, str, str, list[dict[str, Any]]]:
    """解析整篇日报 Markdown，返回 `(doc_title, intro_html, body_html, toc)`。"""
    lines = md_text.replace("\r\n", "\n").split("\n")
    slug_counter: dict[str, int] = {}
    toc: list[dict[str, Any]] = []

    doc_title = f"📊 价值投资日报 · {date}"
    intro_lines: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    cur_h2: str | None = None
    cur_lines: list[str] = []

    for ln in lines:
        m_h1 = _RE_H1.match(ln)
        if m_h1 and cur_h2 is None and not sections:
            doc_title = m_h1.group(1).strip()
            continue
        m_h2 = _RE_H2.match(ln)
        if m_h2:
            if cur_h2 is not None:
                sections.append((cur_h2, cur_lines))
            cur_h2 = m_h2.group(1).strip()
            cur_lines = []
        else:
            if cur_h2 is None:
                # 跳过 md 顶部重复的静态锚点目录行（HTML 已有交互式 TOC）
                if re.match(r"^-\s+\[.+\]\(#.+\)", ln.strip()):
                    continue
                intro_lines.append(ln)
            else:
                cur_lines.append(ln)

    if cur_h2 is not None:
        sections.append((cur_h2, cur_lines))

    intro_html = _render_blocks(intro_lines)
    body_parts: list[str] = []

    for h2_title, sec_lines in sections:
        h2_id = _slugify(h2_title, slug_counter)
        is_appendix = "附录" in h2_title

        if is_appendix:
            toc.append(
                {"id": h2_id, "label": h2_title, "level": 2, "priority": "appendix"}
            )
            appendix_inner = _render_blocks(sec_lines)
            body_parts.append(
                f'<section class="report-section" id="{h2_id}">'
                '<details class="section-fold appendix-fold" data-default-open="false">'
                f'<summary class="section-fold-summary">📋 {_render_inline(h2_title)}</summary>'
                f'<div class="section-fold-body">{appendix_inner}</div>'
                "</details></section>"
            )
            continue

        toc.append({"id": h2_id, "label": h2_title, "level": 2, "priority": "section"})

        # 在 H2 内按 H3 拆分
        pre_h3: list[str] = []
        h3_blocks: list[tuple[str, list[str]]] = []
        cur_h3: str | None = None
        cur_h3_lines: list[str] = []
        for sl in sec_lines:
            m_h3 = _RE_H3.match(sl)
            if m_h3:
                if cur_h3 is not None:
                    h3_blocks.append((cur_h3, cur_h3_lines))
                cur_h3 = m_h3.group(1).strip()
                cur_h3_lines = []
            else:
                if cur_h3 is None:
                    pre_h3.append(sl)
                else:
                    cur_h3_lines.append(sl)
        if cur_h3 is not None:
            h3_blocks.append((cur_h3, cur_h3_lines))

        sec_html_parts = [f'<h2 class="section-title">{_render_inline(h2_title)}</h2>']
        if pre_h3:
            sec_html_parts.append(_render_blocks(pre_h3))
        for h3_t, h3_l in h3_blocks:
            sec_html_parts.append(
                _render_h3_block(h3_t, h3_l, toc=toc, slug_counter=slug_counter)
            )
        body_parts.append(
            f'<section class="report-section" id="{h2_id}">{"".join(sec_html_parts)}</section>'
        )

    return doc_title, intro_html, "\n".join(body_parts), toc


def _render_toc_links(toc: list[dict[str, Any]]) -> str:
    items: list[str] = []
    for entry in toc:
        lvl = entry["level"]
        cls = f"toc-link toc-l{lvl}"
        items.append(
            f'<a class="{cls}" href="#{entry["id"]}" data-target="{entry["id"]}">'
            f'{html.escape(entry["label"])}</a>'
        )
    return "\n".join(items)


_CSS = """\
:root {
  --bg: #f7f8fa;
  --panel: #ffffff;
  --panel-alt: #f0f3f8;
  --fg: #1d232e;
  --dim: #5c6678;
  --line: #dfe4ec;
  --acc: #2563eb;
  --acc-soft: rgba(37, 99, 235, 0.10);
  --must: #dc2626;
  --must-bg: rgba(220, 38, 38, 0.06);
  --worth: #d97706;
  --worth-bg: rgba(217, 119, 6, 0.06);
  --code-bg: #eef2f7;
  --mark-bg: #fde047;
  --mark-fg: #111827;
  --font-size: 16px;
}
html[data-theme="dark"] {
  --bg: #0d1015;
  --panel: #141920;
  --panel-alt: #191f28;
  --fg: #e6e9ef;
  --dim: #8b96a8;
  --line: #232b37;
  --acc: #7c9cff;
  --acc-soft: rgba(124, 156, 255, 0.14);
  --must: #f87171;
  --must-bg: rgba(248, 113, 113, 0.09);
  --worth: #fbbf24;
  --worth-bg: rgba(251, 191, 36, 0.09);
  --code-bg: #191f28;
  --mark-bg: #854d0e;
  --mark-fg: #fef9c3;
}
html[data-font="sm"] { --font-size: 14px; }
html[data-font="md"] { --font-size: 16px; }
html[data-font="lg"] { --font-size: 18px; }
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  background: var(--bg);
  color: var(--fg);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  font-size: var(--font-size);
  line-height: 1.78;
  -webkit-text-size-adjust: 100%;
}
a { color: var(--acc); text-decoration: none; }
a:hover { text-decoration: underline; }
.topbar {
  position: sticky;
  top: 0;
  z-index: 40;
  background: var(--panel);
  border-bottom: 1px solid var(--line);
  padding: 10px 18px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
}
.topbar-meta { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0; }
.brand { font-weight: 700; font-size: 15px; color: var(--fg); }
.pill {
  font-size: 12px;
  color: var(--dim);
  background: var(--panel-alt);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 2px 10px;
  white-space: nowrap;
}
.toolbar { display: flex; flex-wrap: wrap; align-items: center; gap: 6px; }
.search-box {
  display: flex;
  align-items: center;
  gap: 4px;
  background: var(--panel-alt);
  border: 1px solid var(--line);
  border-radius: 8px;
  padding: 3px 8px;
}
.search-box input {
  border: 0;
  background: transparent;
  color: var(--fg);
  font-size: 13px;
  width: 170px;
  outline: none;
}
.search-count { font-size: 11.5px; color: var(--dim); white-space: nowrap; }
.btn {
  cursor: pointer;
  font-size: 12.5px;
  color: var(--fg);
  background: var(--panel-alt);
  border: 1px solid var(--line);
  border-radius: 7px;
  padding: 4px 9px;
  line-height: 1.3;
}
.btn:hover { border-color: var(--acc); color: var(--acc); }
.btn.active { background: var(--acc-soft); border-color: var(--acc); color: var(--acc); font-weight: 600; }
.layout {
  max-width: 1200px;
  margin: 0 auto;
  display: flex;
  align-items: flex-start;
  gap: 24px;
  padding: 20px 18px 80px;
}
.toc-sidebar {
  width: 255px;
  flex: 0 0 255px;
  position: sticky;
  top: 64px;
  max-height: calc(100vh - 84px);
  overflow-y: auto;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 14px 12px;
}
.toc-heading {
  font-size: 12px;
  font-weight: 700;
  color: var(--dim);
  letter-spacing: 0.06em;
  text-transform: uppercase;
  margin: 0 0 8px 6px;
}
.toc-link {
  display: block;
  font-size: 13px;
  color: var(--dim);
  padding: 4px 8px;
  border-radius: 6px;
  line-height: 1.45;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.toc-link:hover { background: var(--panel-alt); color: var(--fg); text-decoration: none; }
.toc-link.on { background: var(--acc-soft); color: var(--acc); font-weight: 600; }
.toc-l3 { padding-left: 16px; font-size: 12.5px; }
.toc-l4 { padding-left: 26px; font-size: 12px; }
.toc-mobile { display: none; margin-bottom: 14px; background: var(--panel); border: 1px solid var(--line); border-radius: 10px; padding: 8px 12px; }
.toc-mobile summary { cursor: pointer; font-weight: 600; font-size: 13.5px; }
.content { flex: 1; min-width: 0; max-width: 860px; }
.doc-header {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 20px 22px;
  margin-bottom: 18px;
}
.doc-header h1 { margin: 0 0 10px; font-size: 1.48em; line-height: 1.35; }
.report-section {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 14px;
  padding: 18px 22px;
  margin-bottom: 18px;
}
h2.section-title {
  font-size: 1.2em;
  margin: 0 0 14px;
  padding-left: 10px;
  border-left: 3.5px solid var(--acc);
  line-height: 1.35;
}
h3 { font-size: 1.05em; margin: 16px 0 10px; }
h4.topic-group {
  font-size: 0.95em;
  color: var(--dim);
  margin: 18px 0 8px;
  padding-bottom: 4px;
  border-bottom: 1px dashed var(--line);
}
p { margin: 9px 0; }
ul, ol { margin: 8px 0; padding-left: 22px; }
li { margin: 5px 0; }
.sub-item { font-size: 0.92em; color: var(--dim); margin-top: 3px; }
code {
  background: var(--code-bg);
  padding: 2px 6px;
  border-radius: 5px;
  font-size: 0.88em;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
hr { border: 0; border-top: 1px solid var(--line); margin: 18px 0; }
blockquote.callout {
  margin: 10px 0;
  padding: 10px 14px;
  border-left: 3px solid var(--acc);
  background: var(--panel-alt);
  border-radius: 0 8px 8px 0;
  font-size: 0.94em;
}
blockquote.callout-warn { border-left-color: var(--must); background: var(--must-bg); }
.table-wrap { overflow-x: auto; margin: 12px 0; border: 1px solid var(--line); border-radius: 10px; }
table { border-collapse: collapse; width: 100%; font-size: 0.9em; min-width: 360px; }
th, td { padding: 8px 11px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; }
th { background: var(--panel-alt); font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: 0; }
details.article-card {
  border: 1px solid var(--line);
  border-radius: 11px;
  margin: 12px 0;
  background: var(--panel);
  overflow: hidden;
}
details.priority-must-read { border-left: 4px solid var(--must); }
details.priority-worth-reading { border-left: 4px solid var(--worth); }
summary.article-summary {
  cursor: pointer;
  list-style: none;
  padding: 12px 15px;
  background: var(--panel-alt);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  font-weight: 600;
}
summary.article-summary::-webkit-details-marker { display: none; }
summary.article-summary::before { content: "▸"; margin-right: 6px; color: var(--dim); transition: transform .15s; }
details[open] > summary.article-summary::before { content: "▾"; }
.article-title { flex: 1; min-width: 200px; }
.article-badges { display: flex; flex-wrap: wrap; gap: 6px; }
.badge {
  font-size: 11.5px;
  font-weight: 500;
  padding: 2px 8px;
  border-radius: 999px;
  border: 1px solid var(--line);
  background: var(--panel);
  color: var(--dim);
}
.badge-author { color: var(--acc); border-color: var(--acc-soft); }
.article-body { padding: 12px 16px 16px; }
details.deep-eval {
  margin: 12px 0;
  border: 1px dashed var(--line);
  border-radius: 9px;
  background: var(--panel-alt);
}
summary.deep-eval-summary {
  cursor: pointer;
  padding: 9px 13px;
  font-size: 0.92em;
  font-weight: 600;
  color: var(--acc);
}
.deep-eval-body { padding: 4px 14px 12px; }
details.section-fold {
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--panel-alt);
  margin: 10px 0;
}
summary.section-fold-summary {
  cursor: pointer;
  padding: 11px 14px;
  font-weight: 600;
  font-size: 0.98em;
}
.section-fold-body { padding: 4px 16px 14px; background: var(--panel); border-top: 1px solid var(--line); border-radius: 0 0 10px 10px; }
mark.search-hit { background: var(--mark-bg); color: var(--mark-fg); border-radius: 3px; padding: 0 2px; }
.search-hidden { display: none !important; }
.footer-note { text-align: center; font-size: 12px; color: var(--dim); margin-top: 22px; }
@media (max-width: 900px) {
  .layout { display: block; padding: 14px 12px 60px; }
  .toc-sidebar { display: none; }
  .toc-mobile { display: block; }
  .doc-header, .report-section { padding: 14px 14px; }
  .search-box input { width: 130px; }
}
@media print {
  .topbar, .toc-sidebar, .toc-mobile, .footer-note { display: none !important; }
  body, html[data-theme="dark"] { background: #ffffff !important; color: #000000 !important; }
  .layout { display: block; max-width: 100%; padding: 0; }
  .content { max-width: 100%; }
  .doc-header, .report-section, details.article-card, details.section-fold, details.deep-eval {
    background: #ffffff !important;
    border-color: #cccccc !important;
    box-shadow: none !important;
  }
  details > summary { break-after: avoid; page-break-after: avoid; }
  a { color: #000000 !important; text-decoration: underline; }
}
"""

_JS = """\
(function () {
  var root = document.documentElement;
  function safeGet(k, def) {
    try { return localStorage.getItem(k) || def; } catch (e) { return def; }
  }
  function safeSet(k, v) {
    try { localStorage.setItem(k, v); } catch (e) {}
  }

  // 1. Theme toggle
  var btnTheme = document.getElementById("btn-theme");
  function applyTheme(t) {
    root.setAttribute("data-theme", t);
    safeSet("xq_v2_theme", t);
    if (btnTheme) btnTheme.textContent = t === "dark" ? "☀️ 亮色" : "🌙 暗色";
  }
  applyTheme(safeGet("xq_v2_theme", "light"));
  if (btnTheme) {
    btnTheme.addEventListener("click", function () {
      applyTheme(root.getAttribute("data-theme") === "dark" ? "light" : "dark");
    });
  }

  // 2. Font size toggle (sm / md / lg)
  var fontBtns = document.querySelectorAll("[data-set-font]");
  function applyFont(sz) {
    root.setAttribute("data-font", sz);
    safeSet("xq_v2_font", sz);
    fontBtns.forEach(function (b) {
      b.classList.toggle("active", b.getAttribute("data-set-font") === sz);
    });
  }
  applyFont(safeGet("xq_v2_font", "md"));
  fontBtns.forEach(function (b) {
    b.addEventListener("click", function () {
      applyFont(b.getAttribute("data-set-font"));
    });
  });

  // 3. Expand all / collapse deep
  var allDetails = Array.prototype.slice.call(document.querySelectorAll("details"));
  function restoreDefaults() {
    allDetails.forEach(function (d) {
      d.open = d.getAttribute("data-default-open") === "true";
    });
  }
  var btnExpand = document.getElementById("btn-expand-all");
  var btnCollapse = document.getElementById("btn-collapse-deep");
  if (btnExpand) {
    btnExpand.addEventListener("click", function () {
      allDetails.forEach(function (d) { d.open = true; });
    });
  }
  if (btnCollapse) {
    btnCollapse.addEventListener("click", function () {
      restoreDefaults();
    });
  }

  // 4. Print helper: expand all details before printing
  var btnPrint = document.getElementById("btn-print");
  var printState = null;
  function openAllForPrint() {
    printState = allDetails.map(function (d) { return d.open; });
    allDetails.forEach(function (d) { d.open = true; });
  }
  function restoreAfterPrint() {
    if (!printState) return;
    allDetails.forEach(function (d, idx) { d.open = !!printState[idx]; });
    printState = null;
  }
  window.addEventListener("beforeprint", openAllForPrint);
  window.addEventListener("afterprint", restoreAfterPrint);
  if (btnPrint) {
    btnPrint.addEventListener("click", function () { window.print(); });
  }

  // 5. Real-time search with <mark> highlight
  var searchInput = document.getElementById("search-input");
  var searchCount = document.getElementById("search-count");
  var searchClear = document.getElementById("search-clear");
  var mainEl = document.getElementById("report-main");

  function clearHighlights() {
    if (!mainEl) return;
    var marks = mainEl.querySelectorAll("mark.search-hit");
    marks.forEach(function (m) {
      var parent = m.parentNode;
      if (!parent) return;
      parent.replaceChild(document.createTextNode(m.textContent || ""), m);
      parent.normalize();
    });
  }

  function highlightContainer(container, terms) {
    var hits = 0;
    var walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, null);
    var nodes = [];
    var node;
    while ((node = walker.nextNode())) {
      if (node.parentNode && node.parentNode.nodeName !== "SCRIPT" && node.parentNode.nodeName !== "STYLE") {
        nodes.push(node);
      }
    }
    var escapedTerms = terms.map(function (t) {
      return t.replace(/[.*+?^${}()|[\\]\\\\]/g, "\\\\$&");
    });
    var re = new RegExp("(" + escapedTerms.join("|") + ")", "gi");
    nodes.forEach(function (textNode) {
      var text = textNode.nodeValue || "";
      if (!re.test(text)) return;
      re.lastIndex = 0;
      var frag = document.createDocumentFragment();
      var last = 0;
      var m;
      while ((m = re.exec(text)) !== null) {
        if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
        var mark = document.createElement("mark");
        mark.className = "search-hit";
        mark.textContent = m[0];
        frag.appendChild(mark);
        hits += 1;
        last = re.lastIndex;
      }
      if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
      if (textNode.parentNode) textNode.parentNode.replaceChild(frag, textNode);
    });
    return hits;
  }

  function runSearch(rawQuery) {
    clearHighlights();
    var q = (rawQuery || "").trim();
    var blocks = mainEl ? Array.prototype.slice.call(mainEl.querySelectorAll(".searchable-block")) : [];
    var items = mainEl ? Array.prototype.slice.call(mainEl.querySelectorAll(".section-fold .searchable-item")) : [];
    if (!q) {
      blocks.forEach(function (b) { b.classList.remove("search-hidden"); });
      items.forEach(function (it) { it.classList.remove("search-hidden"); });
      restoreDefaults();
      if (searchCount) searchCount.textContent = "";
      return;
    }
    var terms = q.toLowerCase().split(/\\s+/).filter(Boolean);
    var matchedBlocks = 0;
    var totalHits = 0;

    blocks.forEach(function (b) {
      var txt = (b.textContent || "").toLowerCase();
      var ok = terms.every(function (t) { return txt.indexOf(t) !== -1; });
      b.classList.toggle("search-hidden", !ok);
      if (ok) {
        matchedBlocks += 1;
        b.open = true;
        b.querySelectorAll("details").forEach(function (sub) { sub.open = true; });
        totalHits += highlightContainer(b, terms);
      }
    });

    var foldSections = mainEl ? mainEl.querySelectorAll("details.section-fold") : [];
    foldSections.forEach(function (sec) {
      var secItems = sec.querySelectorAll(".searchable-item");
      var anyHit = false;
      secItems.forEach(function (it) {
        var txt = (it.textContent || "").toLowerCase();
        var ok = terms.every(function (t) { return txt.indexOf(t) !== -1; });
        it.classList.toggle("search-hidden", !ok);
        if (ok) {
          anyHit = true;
          matchedBlocks += 1;
          totalHits += highlightContainer(it, terms);
        }
      });
      if (anyHit) sec.open = true;
    });

    if (searchCount) {
      searchCount.textContent = "命中 " + totalHits + " 处 / " + matchedBlocks + " 项";
    }
  }

  if (searchInput) {
    searchInput.addEventListener("input", function () { runSearch(searchInput.value); });
  }
  if (searchClear && searchInput) {
    searchClear.addEventListener("click", function () {
      searchInput.value = "";
      runSearch("");
      searchInput.focus();
    });
  }

  // 6. Active TOC highlight on scroll
  var tocLinks = Array.prototype.slice.call(document.querySelectorAll(".toc-sidebar .toc-link"));
  if ("IntersectionObserver" in window && tocLinks.length) {
    var linkMap = {};
    tocLinks.forEach(function (a) { linkMap[a.getAttribute("data-target")] = a; });
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (e.isIntersecting && linkMap[e.target.id]) {
          tocLinks.forEach(function (a) { a.classList.remove("on"); });
          linkMap[e.target.id].classList.add("on");
        }
      });
    }, { rootMargin: "-70px 0px -70% 0px", threshold: 0 });
    Object.keys(linkMap).forEach(function (id) {
      var el = document.getElementById(id);
      if (el) io.observe(el);
    });
  }
})();
"""


def render_report_html_from_md(
    md_text: str,
    *,
    date: str,
    meta: dict[str, Any] | None = None,
) -> str:
    """将价值投资日报 Markdown 渲染为单文件自包含 HTML 加强版（Q4=C）。

    Args:
        md_text: 符合 C-1…C-10 契约的日报 Markdown（兼容 V1 旧版 md 回放）
        date: 日报日期（YYYY-MM-DD）
        meta: 可选 `{date}.json` sidecar 字典（用于丰富覆盖/统计徽章）

    Returns:
        完整单文件 HTML 字符串（零外链样式/脚本）
    """
    eff_chars, minutes = estimate_reading_stats(md_text)
    cov_summary = _extract_coverage_summary(md_text, meta)
    doc_title, intro_html, body_html, toc = _parse_document(
        md_text, date=date, meta=meta
    )
    toc_links_html = _render_toc_links(toc)

    cov_pill = (
        f'<span class="pill">{html.escape(cov_summary)}</span>' if cov_summary else ""
    )
    read_pill = f'<span class="pill">⏱ 约 {minutes} 分钟 · {eff_chars:,} 字</span>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light" data-font="md">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(doc_title)}</title>
<style>
{_CSS}
</style>
</head>
<body>
<header class="topbar" role="banner">
  <div class="topbar-meta">
    <span class="brand">📊 价值投资日报 · {html.escape(date)}</span>
    {read_pill}
    {cov_pill}
  </div>
  <div class="toolbar" role="toolbar" aria-label="阅读工具栏">
    <label class="search-box" aria-label="搜索日报">
      <span>🔍</span>
      <input type="search" id="search-input" placeholder="搜索标题 / 标的 / 正文…">
      <span class="search-count" id="search-count"></span>
      <button type="button" class="btn" id="search-clear" title="清除搜索">✕</button>
    </label>
    <button type="button" class="btn" id="btn-expand-all" title="展开全部折叠块">展开全部</button>
    <button type="button" class="btn" id="btn-collapse-deep" title="恢复默认折叠（必读展开、深度与参考折叠）">默认折叠</button>
    <button type="button" class="btn" data-set-font="sm" title="小字号">A-</button>
    <button type="button" class="btn active" data-set-font="md" title="默认字号">A</button>
    <button type="button" class="btn" data-set-font="lg" title="大字号">A+</button>
    <button type="button" class="btn" id="btn-theme" title="切换亮色/暗色模式">🌙 暗色</button>
    <button type="button" class="btn" id="btn-print" title="打印 / 导出 PDF">🖨 打印</button>
  </div>
</header>

<div class="layout">
  <aside class="toc-sidebar" aria-label="目录导航">
    <div class="toc-heading">目录导航</div>
    <nav id="toc-nav">
      {toc_links_html}
    </nav>
  </aside>

  <main class="content" id="report-main">
    <details class="toc-mobile" data-default-open="false">
      <summary>📑 目录导航</summary>
      <nav>{toc_links_html}</nav>
    </details>

    <section class="doc-header">
      <h1>{_render_inline(doc_title)}</h1>
      {intro_html}
    </section>

    {body_html}

    <div class="footer-note">单文件离线阅读版（V2.0 HTML 加强版）· 无外部资源依赖</div>
  </main>
</div>

<script>
{_JS}
</script>
</body>
</html>
"""


def write_report_html(
    md_text: str,
    html_path: Path,
    *,
    date: str,
    meta: dict[str, Any] | None = None,
    enabled: bool | None = None,
) -> Path | None:
    """按开关生成并写入 HTML 文件；关闭时返回 None 且不写盘。"""
    if enabled is None:
        enabled = is_html_export_enabled()
    if not enabled:
        return None
    html_str = render_report_html_from_md(md_text, date=date, meta=meta)
    html_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = html_path.with_suffix(".html.tmp")
    tmp_path.write_text(html_str, encoding="utf-8")
    os.replace(tmp_path, html_path)
    return html_path
