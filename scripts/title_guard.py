"""标题可用性判定 —— 站点栏目标题 / 列表占位符都不算「文章标题」。

为什么需要
----------
雪球详情页在**没渲染出文章标题**时，`document.title` 会退回站点栏目标题
``雪球-聪明的投资者都在这里``；列表页还会把截断提示 ``展开`` 连同图标字体字符
（``\\ue63c``）一起带出来。两者都会被当成真标题写进 ``index.json`` 与 ``.md``，
最终在日报里显示成一篇文章。

实测（2026-10-09）：``data/index.json`` 里 7 条标题是 ``雪球-聪明的投资者都在这里``，
全部来自同一个只发图不发字的账号（永庆好公司）。今天那篇还顺着
``sync_raw_articles_to_ima.py`` 上传进了 IMA 知识库。

为什么单开一个模块、不并进 `xueqiu_analyzer.waf`
------------------------------------------------
``is_error_page`` 已经拦得住「标题为空」；这里补的是**标题非空、但根本不是标题**
这一格。不并进 waf.py 是因为那个模块的契约是**风控拦截**：它的判定会连带触发
重试 / 重启浏览器，并计入 ``blocked_articles``。站点栏目标题是**渲染不全** ——
页面并没有被拦，把它算成 WAF 会让刚理顺的拦截口径重新变脏。

只做**精确匹配**，不做子串：标题里出现「雪球」两个字的正常文章多得是。
"""

from __future__ import annotations

import re

# 详情页没渲染出文章标题时 `document.title` 回落的站点栏目标题。
SITE_CHROME_TITLES = frozenset({"雪球-聪明的投资者都在这里", "雪球"})

# 列表页的截断提示/纯图片占位符被当成标题抓下来时的形态。
LIST_PLACEHOLDER_TITLES = frozenset({"展开", "全文", "阅读全文", "查看图片"})

# 图标字体用的私有区字符（U+E000–U+F8FF）：列表页的截断提示「展开」后面
# 会跟一个 U+E63C 图标字形。不清掉的话，`展开\ue63c` 就落不进上面那条精确匹配。
_PUA_CHARS = re.compile(r'[\ue000-\uf8ff]')

# 正文首个 Markdown 一级标题（排除 ## 及以上二级标题）
_BODY_H1_RE = re.compile(r'^#\s+(.+?)\s*$', re.MULTILINE)

# 雪球股票标签：$股票名(CODE)$ 或 $CODE$
_STOCK_TAG_RE = re.compile(r'\$[^$\n]{1,40}\$')

# 尾部粘连的元数据尾巴（保留「（慧博出品）」等转载标记，避免影响 HC-01 转载检测）
_TRAILING_META_RE = re.compile(
    r'(?:\s+(?:作者[:：]|文章来源[:：]|来源[:：]|发布于).*$|\s+查看图片$)'
)

# 句末标点（用于在超长列表首行中优先按完整句截断）
_SENTENCE_END_CHARS = ('。', '！', '？', '!', '?')

# 自然收口 ①：右括号后紧接条目序号（1、 / 1. / 一、）或换行
_PAREN_BOUNDARY_RE = re.compile(
    r'[）)][ \t]*(?:\n|\d+[、.．]|[一二三四五六七八九十]+[、.．])'
)

# 自然收口 ②：分句标点（在 18–55 字区间内找最后一个，截到标点之前且不加 …）
_CLAUSE_BREAK_CHARS = ('；', '：', '，', ',', '、')


def normalize_title(title: str) -> str:
    """去掉首尾空白与图标字体字符。"""
    return _PUA_CHARS.sub('', title or '').strip()


def extract_body_h1(body: str) -> str:
    """从正文 Markdown 中提取首个一级标题（`# ...`），无则返回空串。"""
    if not body:
        return ''
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith('# ') and not stripped.startswith('##'):
            candidate = normalize_title(stripped[2:])
            if candidate:
                return candidate
        # 若正文已经开始且遇到分隔线/非空内容，仍继续扫描前 15 行（兼容顶部来源声明行）
    m = _BODY_H1_RE.search(body)
    if m:
        return normalize_title(m.group(1))
    return ''


def clean_display_title(raw_title: str, max_len: int = 60) -> str:
    """清洗并规整展示标题：去图标/不间断空格/$股票$标签/尾部杂项，超长按句读截断。

    注意：保留「（慧博出品）」等转载来源标注，不破坏 HC-01 转载识别。
    """
    text = normalize_title(raw_title)
    if not text:
        return ''
    # 归一不间断空格/全角空格与换行（先保留 \n 供右括号+换行自然边界识别）
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = text.replace('\xa0', ' ').replace('\u3000', ' ')
    # 去掉雪球股票标签 $...$
    text = _STOCK_TAG_RE.sub(' ', text)
    # 去掉末尾的「查看图片」「作者：...」「发布于...」等粘连尾巴
    text = _TRAILING_META_RE.sub('', text)
    # 压缩水平空白，清理标点前多余空格，暂保留换行符
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'[ \t]*\n[ \t]*', '\n', text).strip()
    text = re.sub(r'[ \t]+([，。！？；：、,.;:!?）)])', r'\1', text)
    text = re.sub(r'([（(])[ \t]+', r'\1', text)
    # 去掉尾部残留的雪球站点后缀（兼容兜底）
    text = re.sub(r'\s*[-–—]\s*雪球\s*$', '', text).strip()

    if not text:
        return ''
    # 供占位符判定使用单行化版本
    flat_text = re.sub(r'\s+', ' ', text).strip()
    if flat_text in SITE_CHROME_TITLES or flat_text in LIST_PLACEHOLDER_TITLES:
        return ''

    is_list_truncated = bool(re.search(r'\.{3,}$', flat_text))
    if (max_len > 0 and len(flat_text) > max_len) or is_list_truncated:
        # 列表首行被雪球截断（尾部带 ...）或超长时，优先按自然分句边界收口
        stripped_raw = re.sub(r'(?:\.{3,}|…+)$', '', text).strip()
        stripped_flat = re.sub(r'\s+', ' ', stripped_raw).strip()
        window_raw = stripped_raw[:max_len] if max_len > 0 else stripped_raw
        window = stripped_flat[:max_len] if max_len > 0 else stripped_flat

        # 优先级 0：在 [12, max_len] 范围内找最后一个完整句末标点
        best_cut = -1
        for idx, ch in enumerate(window):
            if ch in _SENTENCE_END_CHARS and idx + 1 >= 12:
                best_cut = idx + 1
        if best_cut > 0:
            return window[:best_cut].strip()

        # 优先级 ①：右括号 ）/) 后紧接序号（1、/1./一、）或换行，且长度 ≥12 字
        paren_cut = -1
        for m in _PAREN_BOUNDARY_RE.finditer(window_raw):
            candidate = re.sub(r'\s+', ' ', window_raw[: m.start() + 1]).strip()
            if len(candidate) >= 12:
                paren_cut = m.start() + 1
        if paren_cut > 0:
            return re.sub(r'\s+', ' ', window_raw[:paren_cut]).strip()

        # 优先级 ②：18–55 字区间内存在最后一个分句标点（；：，,、），截到标点之前
        clause_end = min(55, len(window) - 1)
        clause_cut = -1
        for idx in range(clause_end, 17, -1):
            if window[idx] in _CLAUSE_BREAK_CHARS:
                clause_cut = idx
                break
        if clause_cut >= 18:
            return window[:clause_cut].rstrip(' ；：，,、').strip()

        # 优先级 ③：纯连续长串无任何自然边界，硬截到 max_len-1 并补单个省略号
        if max_len > 0 and len(flat_text) > max_len:
            cut = stripped_flat[: max_len - 1].rstrip(' ，、：:;；,.')
            return f'{cut}…' if cut else stripped_flat[:max_len]
        return flat_text
    return flat_text


def is_usable_title(title: str) -> bool:
    """这个字符串能不能当文章标题用。"""
    t = normalize_title(title)
    return bool(t) and t not in SITE_CHROME_TITLES and t not in LIST_PLACEHOLDER_TITLES


def resolve_title(
    detail_title: str,
    list_title: str = '',
    body_title: str = '',
) -> str:
    """正文 H1 优先 → 详情标题 → 列表标题（清洗规整）；都不可用返回空串。

    向后兼容两参调用 ``resolve_title(detail_title, list_title)``。
    不能写成 ``detail or list`` —— 空串才会走 ``or`` 的右边，而这里要拦的是
    ``雪球-聪明的投资者都在这里``、``查看图片`` 这类**非空但没用**的值。
    """
    for candidate in (body_title, detail_title, list_title):
        if not is_usable_title(candidate):
            continue
        cleaned = clean_display_title(candidate)
        if is_usable_title(cleaned):
            return cleaned
    return ''
