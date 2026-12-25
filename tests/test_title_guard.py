"""标题可用性 —— 站点栏目标题 / 列表占位符不该被当成文章标题（2026-10-09）.

背景：雪球详情页没渲染出文章标题时 `document.title` 会退回站点栏目
`雪球-聪明的投资者都在这里`。它是**非空**的，所以躲过了 `is_error_page` 的
「空标题算错误页」判定，一路写进 `index.json` 与 `.md`，在日报「参考」段里
显示成一篇正常文章。实测 `data/index.json` 里 7 条这样的标题，全部来自
同一个只发图不发字的账号（永庆好公司）。

另一条同源：列表页的截断提示 `展开` 会连图标字形一起被抓成标题（`展开\ue63c`），
在详情标题不可用时就会顶上。
"""

from __future__ import annotations

import datetime
import json
from unittest.mock import MagicMock

import pytest

import scripts.generate_report as gr
import scripts.opencli_extractor as oe
from scripts.crawler_nodriver import XueqiuCrawlerNodriver
from scripts.title_guard import (
    clean_display_title,
    extract_body_h1,
    is_usable_title,
    normalize_title,
    resolve_title,
)

CHROME = "雪球-聪明的投资者都在这里"


# ── 判定本身 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("title", [CHROME, "雪球", f"  {CHROME}  "])
def test_site_chrome_titles_are_not_usable(title):
    assert is_usable_title(title) is False


@pytest.mark.parametrize(
    "title", ["展开", "展开\ue63c", "全文", "阅读全文", "查看图片", "查看图片\ue63c"]
)
def test_list_placeholders_are_not_usable(title):
    assert is_usable_title(title) is False


@pytest.mark.parametrize(
    "title",
    [
        "这么糊，那算了吧",
        "把他们在亚马逊和 Temu 上的运营费用进行比较",
        "我看好雪球",  # 含「雪球」但是正常标题 —— 只做精确匹配，不做子串
        "主动vs被动展开",  # 截断痕迹留着，但不能因为尾巴像占位符就整条扔掉
    ],
)
def test_real_titles_stay_usable(title):
    assert is_usable_title(title) is True


@pytest.mark.parametrize("title", ["", "   ", None])
def test_blank_titles_are_not_usable(title):
    assert is_usable_title(title) is False


def test_normalize_strips_icon_font_glyphs():
    assert normalize_title("展开\ue63c") == "展开"
    assert normalize_title("  某标题\ue63c ") == "某标题"


# ── 兜底链 ──────────────────────────────────────────────────────────────


def test_resolve_prefers_the_detail_title():
    assert resolve_title("真标题", "列表标题") == "真标题"


def test_resolve_falls_back_to_the_list_title():
    """这就是原来的漏洞：`detail or list` 对非空但没用的值不会回退."""
    assert resolve_title(CHROME, "列表标题") == "列表标题"


def test_resolve_returns_empty_when_neither_is_usable():
    assert resolve_title(CHROME, "展开\ue63c") == ""
    assert resolve_title("", "") == ""


# ── crawler 接线 ────────────────────────────────────────────────────────


def _crawler(monkeypatch, detail: dict, tmp_path) -> XueqiuCrawlerNodriver:
    """走**真实的 `OpencliExtractor`**，只把最底层的模块函数换掉.

    与 test_waf_observability 同一套做法：手写的假 `_opencli` 会把
    `get_article_content` 重建 dict 时丢字段这类真问题一起遮掉。
    """
    crawler = object.__new__(XueqiuCrawlerNodriver)
    crawler.logger = MagicMock()
    crawler.index = {"articles": {}}
    crawler._waf_blocked_articles = 0
    crawler.data_dir = tmp_path
    crawler.index_file = tmp_path / "index.json"
    crawler._opencli = oe.OpencliExtractor()
    monkeypatch.setattr(oe, "get_article_content", lambda _url, _session: dict(detail))
    return crawler


def test_crawler_uses_the_list_title_when_the_detail_title_is_chrome(
    monkeypatch, tmp_path
):
    crawler = _crawler(
        monkeypatch,
        {"url": "u", "title": CHROME, "content": "正文" * 100, "waf_detected": False},
        tmp_path,
    )

    saved = crawler._extract_and_save_opencli(
        {"article_id": "1", "url": "https://xueqiu.com/1/1", "title": "列表里的真标题"},
        "1",
        "u",
    )

    assert saved is True
    entry = crawler.index["articles"]["1_1"]
    assert entry["title"] == "列表里的真标题", "站点栏目标题不能落进索引"
    on_disk = (tmp_path / "1" / "1.md").read_text(encoding="utf-8")
    assert on_disk.startswith("# 列表里的真标题")
    assert CHROME not in on_disk


def test_crawler_skips_an_article_with_no_usable_title(monkeypatch, tmp_path):
    """列表标题也是占位符 → 没有可用标题，不落盘，且**不能**算成 WAF 拦截."""
    crawler = _crawler(
        monkeypatch,
        {
            "url": "u",
            "title": CHROME,
            "content": "来源：雪球App",
            "waf_detected": False,
        },
        tmp_path,
    )

    saved = crawler._extract_and_save_opencli(
        {
            "article_id": "411546152",
            "url": "https://xueqiu.com/1/1",
            "title": "展开\ue63c",
        },
        "1",
        "u",
    )

    assert saved is False
    assert crawler.index["articles"] == {}
    assert not (tmp_path / "1").exists(), "不该留下任何落盘文件"
    assert crawler._waf_blocked_articles == 0, "渲染不全 ≠ 风控拦截，别混成一个数"


# ── 日报接线 ────────────────────────────────────────────────────────────


def _write_article(data, article_id: str, title: str, body: str) -> None:
    user = data / "9"
    user.mkdir(parents=True, exist_ok=True)
    md = user / f"{article_id}.md"
    md.write_text(
        f"# {title}\n\n> 作者：某人\n> 原文链接：https://xueqiu.com/9/{article_id}\n\n"
        f"---\n\n{body}\n\n---\n\n*爬取时间：x*\n",
        encoding="utf-8",
    )
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    index_file = data / "index.json"
    index = (
        json.loads(index_file.read_text(encoding="utf-8"))
        if index_file.exists()
        else {"articles": {}}
    )
    index["articles"][f"9_{article_id}"] = {
        "article_id": article_id,
        "user_id": "9",
        "title": title,
        "author": "某人",
        "crawl_time": f"{today}T08:00:00",
        "filepath": str(md),
    }
    index_file.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")


def test_get_today_articles_drops_chrome_titled_articles(tmp_path):
    """回归：带站点栏目标题的文章原来会以「一篇正常文章」进日报的参考段.

    那篇的真实内容只剩「来源：雪球App…」，`is_error_page` 判它没问题
    （标题非空、正文不命中风控词），只有标题可用性这一条能拦住。
    """
    data = tmp_path / "data"
    _write_article(data, "1", CHROME, "来源：雪球App，作者： 永庆好公司")
    _write_article(
        data, "2", "把他们在亚马逊和 Temu 上的运营费用进行比较", "正文" * 100
    )

    titles = [a["title"] for a in gr.get_today_articles(str(data))]

    assert titles == ["把他们在亚马逊和 Temu 上的运营费用进行比较"]


def test_get_today_articles_keeps_normal_titles(tmp_path):
    """对照：同一篇文章换个正常标题就必须留下 —— 证明上面拦的确实是标题本身."""
    data = tmp_path / "data"
    _write_article(data, "1", "我看好雪球", "正文" * 100)

    assert len(gr.get_today_articles(str(data))) == 1


# ── T1-1 真标题修复（正文 H1 优先 + $...$ 清洗 + 查看图片 + ≤60 句读截断）──


def test_extract_body_h1_picks_first_h1_and_ignores_h2():
    body = (
        "\n## 二级标题不算\n\n"
        "# 巨龙铜矿再增储580万吨：单吨对价摊薄至245元，三期剑指500亿利润\n\n"
        "来自专栏\n# 第二个标题不覆盖\n"
    )
    assert (
        extract_body_h1(body)
        == "巨龙铜矿再增储580万吨：单吨对价摊薄至245元，三期剑指500亿利润"
    )
    assert extract_body_h1("## 只有二级标题\n正文") == ""
    assert extract_body_h1("") == ""


def test_clean_display_title_strips_stock_tags_nbsp_and_trailing_noise():
    raw_pic = "一生只做对一件事:GPM每年增长0.5%。$创科实业(00669)$\xa0查看图片"
    assert clean_display_title(raw_pic) == "一生只做对一件事:GPM每年增长0.5%。"

    raw_pic_only = "$创科实业(00669)$\xa0查看图片"
    assert clean_display_title(raw_pic_only) == ""

    raw_huibo = (
        "量子科技行业深度：行业现状、挑战与前景、产业链及相关公司深度梳理"
        "（慧博出品）（二）\xa0作者：慧博智能投研（3）技术路线..."
    )
    cleaned = clean_display_title(raw_huibo)
    assert "（慧博出品）" in cleaned
    assert "作者：" not in cleaned
    assert len(cleaned) <= 60


def test_clean_display_title_truncates_at_sentence_boundary_or_60_chars():
    # 林文丰 12-25 短帖样本：含 $拼多多(PDD)$ 与句号
    raw = (
        "2018\xa0年\xa04\xa0月\xa04\xa0日，《财经》问$拼多多(PDD)$\xa0黄峥，"
        "为什么早年做电商代运营和游戏公司。黄峥先说自己未来想做一家伟大的公司..."
    )
    cleaned = clean_display_title(raw)
    assert "$拼多多(PDD)$" not in cleaned
    assert cleaned.endswith("。")
    assert len(cleaned) <= 60

    # 无句末标点的超长标题应硬截断在 ≤60 并补单个省略号
    no_punct = (
        "这是一个完全没有句末标点符号但是长度远远超过六十个字符限制的测试长标题"
        "用来验证截断逻辑是否生效并且只保留单个省略号不会产生多余尾巴"
    )
    assert len(no_punct) > 60
    cut = clean_display_title(no_punct)
    assert len(cut) <= 60
    assert cut.endswith("…")
    assert not cut.endswith("...")


def test_resolve_title_prefers_body_h1_over_detail_and_list():
    h1 = "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？"
    truncated_list = (
        "2500\xa0亿扫货英伟达！SpaceX\xa0的算力豪赌能成吗？\xa0$SpaceX(SPCX)$\xa0"
        "12\xa0月\xa023\xa0日，据《纽约时报》报道..."
    )
    assert resolve_title(CHROME, truncated_list, h1) == h1
    assert resolve_title("某详情标题", truncated_list, h1) == h1
    # 无 H1 时退回 detail，再退回 list（清洗后）
    assert resolve_title(CHROME, truncated_list, "") == (
        "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？"
    )
    # 全部为占位符返回空串
    assert resolve_title(CHROME, "查看图片", "") == ""


def test_real_1225_samples_extract_true_h1():
    from pathlib import Path

    repo = Path(__file__).resolve().parent.parent
    samples = [
        (
            repo / "data/3452146899/422143919.md",
            "巨龙铜矿再增储580万吨：单吨对价摊薄至245元，三期剑指500亿利润",
        ),
        (
            repo / "data/6249637706/422186884.md",
            "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？",
        ),
    ]
    for path, expected in samples:
        if not path.exists():
            pytest.skip(f"本地样本不存在: {path}")
        raw = path.read_text(encoding="utf-8")
        body = raw.split("\n---\n")[1]
        h1 = extract_body_h1(body)
        assert resolve_title(CHROME, raw.splitlines()[0][2:], h1) == expected


def test_clean_display_title_natural_clause_boundaries_without_ellipsis():
    """热修验证：无句末标点时优先按右括号+序号/换行、分句标点自然收口，纯无标点才加 …。"""
    # ① 12-25 真实样本 1936609590/422238113（逸修1）：右括号后紧接 1、
    yixiu_raw = (
        "最近有一些朋友问小镇国际服的问题，统一回复（之前在评论里也回复过）"
        "1、首先要清楚，游戏产品流水本质上是不可预测的，也不是..."
    )
    assert clean_display_title(yixiu_raw) == (
        "最近有一些朋友问小镇国际服的问题，统一回复（之前在评论里也回复过）"
    )

    # ① 右括号后紧接换行（总长 >60 字触发截断分支）
    paren_newline = (
        "关于四季度产能爬坡的几点补充说明（含海外工厂最新口径）\n"
        "详细拆解一下明年上半年毛利率变化区间和折旧节奏测算表数据以及各区域产能利用率走势分析"
    )
    assert len(paren_newline) > 60
    assert clean_display_title(paren_newline) == (
        "关于四季度产能爬坡的几点补充说明（含海外工厂最新口径）"
    )

    # ② 18–55 字区间内最后一个分句标点（去除尾随标点、不追加 …）
    clause_raw = (
        "还有5个交易日，今天亏损18滴血，还有33滴血的安全垫（图中游戏仓截止昨天的收益）"
        "当然主仓亏得就多了，亏损1%，不过主仓持仓很稳"
    )
    clause_out = clean_display_title(clause_raw)
    assert clause_out == (
        "还有5个交易日，今天亏损18滴血，还有33滴血的安全垫（图中游戏仓截止昨天的收益）当然主仓亏得就多了，亏损1%"
    )
    assert not clause_out.endswith(("…", "...", "，"))
    assert 18 <= len(clause_out) <= 55

    # ③ 纯连续长串无任何标点 → 仍按硬截并追加单个 …
    pure_long = (
        "这是一段完全没有任何标点符号或括号边界并且长度超过六十个字符的纯连续长标题"
        "用于确认找不到自然收口边界时仍然稳定回退到省略号截断逻辑"
    )
    pure_out = clean_display_title(pure_long)
    assert len(pure_out) <= 60
    assert pure_out.endswith("…")
    assert not pure_out.endswith("...")
