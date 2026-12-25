#!/usr/bin/env python3
"""T1-2 单元测试：市场分类括号代码解析 + 热门股票按频次 + 「其他」口径 + 参考摘要数据字段。"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

from analyzer import (  # noqa: E402
    classify_stock_market,
    extract_stock_code,
    rank_hot_stocks,
    summarize_markets,
)
from report_v2.schema import ArticleResultV2  # noqa: E402
from report_v2.select import summarize_reference_items  # noqa: E402


# ── classify_stock_market 括号代码解析 ──────────────────────────────────


def test_classify_market_parenthesized_codes():
    """核心修复：LLM 输出 `名称(CODE)` 格式不再全部掉进「其他」。"""
    assert classify_stock_market("SpaceX(SPCX)") == "美股"
    assert classify_stock_market("英伟达(NVDA)") == "美股"
    assert classify_stock_market("伯克希尔(BRK.B)") == "美股"
    assert classify_stock_market("中国宏桥(01378.HK)") == "港股"
    assert classify_stock_market("腾讯控股（00700.HK）") == "港股"
    assert classify_stock_market("首钢朗泽(02553)") == "港股"
    assert classify_stock_market("宏桥控股(002379.SZ)") == "A股"
    assert classify_stock_market("三星电气(601567.SH)") == "A股"
    assert classify_stock_market("科创50(SH000688)") == "A股"
    assert classify_stock_market("贵州茅台(600519)") == "A股"
    assert classify_stock_market("任天堂(7974.T)") == "日股"
    assert classify_stock_market("$拼多多(PDD)$") == "美股"
    assert classify_stock_market("丰宜科技") == "其他"


def test_extract_stock_code():
    assert extract_stock_code("英伟达(NVDA)") == "NVDA"
    assert extract_stock_code("腾讯控股（00700.HK）") == "00700.HK"
    assert extract_stock_code("$SpaceX(SPCX)$") == "SPCX"
    assert extract_stock_code("600519") == "600519"


def test_summarize_markets_12_25_exact_coverage_and_other_isolation():
    """12-25 真实股票列表应识别出 A股、港股、美股，且「其他」不混入 markets_covered。"""
    stocks_1225 = [
        "SpaceX(SPCX)",
        "英伟达(NVDA)",
        "博通(AVGO)",
        "甲骨文(ORCL)",
        "Meta(META)",
        "亚马逊(AMZN)",
        "中国宏桥(01378.HK)",
        "中国海洋石油(00883.HK)",
        "宏桥控股(002379.SZ)",
        "IBM(IBM)",
        "IonQ(IONQ)",
        "谷歌(GOOGL)",
        "阿斯麦(ASML)",
        "科创50(SH000688)",
        "心动公司(02400.HK)",
        "麦当劳(MCD)",
        "沃尔玛(WMT)",
        "未上市某企业",
    ]
    res = summarize_markets(stocks_1225)
    assert res["markets_covered"] == ["A股", "港股", "美股"]
    assert "其他" not in res["markets_covered"]
    assert res["has_other"] is True
    assert res["other_stocks"] == ["未上市某企业"]


# ── rank_hot_stocks 按频次排序 ──────────────────────────────────────────


def test_rank_hot_stocks_by_frequency_and_merges_aliases():
    """热门股票必须按出现篇数排序（不再是第一篇文章的前 5 只），同篇去重，代码别名合并。"""
    items = [
        ArticleResultV2(
            id="1/1",
            uid="1",
            article_id="1",
            author="海豚",
            title="t1",
            url="https://xueqiu.com/1/1",
            priority="must_read",
            stocks=[
                "SpaceX(SPCX)",
                "英伟达(NVDA)",
                "NVDA",  # 同篇重复应只计 1 次
                "甲骨文(ORCL)",
            ],
        ),
        ArticleResultV2(
            id="2/2",
            uid="2",
            article_id="2",
            author="慧博",
            title="t2",
            url="https://xueqiu.com/2/2",
            priority="worth_reading",
            stocks=["阿斯麦(ASML)", "英伟达(NVDA)", "科创50(SH000688)"],
        ),
        ArticleResultV2(
            id="3/3",
            uid="3",
            article_id="3",
            author="吉吉",
            title="t3",
            url="https://xueqiu.com/3/3",
            priority="worth_reading",
            stocks=["NVDA", "中国宏桥(01378.HK)"],  # 裸代码与 英伟达(NVDA) 合并
        ),
    ]

    hot = rank_hot_stocks(items, top_n=5)
    assert hot[0]["stock"] == "英伟达(NVDA)"
    assert hot[0]["count"] == 3
    assert hot[0]["market"] == "美股"
    # 同为 1 次时，必读文章提及的优先于值得关注
    assert hot[1]["stock"] in {"SpaceX(SPCX)", "甲骨文(ORCL)"}


def test_rank_hot_stocks_supports_v1_pair_signature():
    articles = [{"title": "a1"}, {"title": "a2"}]
    results = [
        {
            "quality_passed": True,
            "priority": "worth_reading",
            "analysis": {"related_stocks": ["中国宏桥(01378.HK)", "英伟达(NVDA)"]},
        },
        {
            "quality_passed": True,
            "priority": "must_read",
            "analysis": {"related_stocks": ["英伟达(NVDA)"]},
        },
    ]
    hot = rank_hot_stocks(articles, results, top_n=5)
    assert hot[0]["stock"] == "英伟达(NVDA)"
    assert hot[0]["count"] == 2


# ── 参考摘要数据字段支持 ────────────────────────────────────────────────


def test_summarize_reference_items_valid_has_summary_and_invalid_has_issues():
    valid_ref = ArticleResultV2(
        id="1/10",
        uid="1",
        article_id="10",
        author="永庆好公司",
        title="都是周期",
        url="https://xueqiu.com/1/10",
        priority="reference",
        quality_passed=True,
        summary="所有行业都有投入周期、释放周期和再投入周期，需在低谷布局而非高点追涨。",
    )
    invalid_ref = ArticleResultV2(
        id="1/11",
        uid="1",
        article_id="11",
        author="永庆好公司",
        title="mark",
        url="https://xueqiu.com/1/11",
        priority="reference",
        quality_passed=False,
        issues=["正文为空或过短(4字符)"],
        demoted_reason="short_post",
    )
    must = ArticleResultV2(
        id="2/12",
        uid="2",
        article_id="12",
        author="海豚",
        title="必读",
        url="https://xueqiu.com/2/12",
        priority="must_read",
        quality_passed=True,
        summary="不该进参考",
    )

    refs = summarize_reference_items([valid_ref, invalid_ref, must], max_chars=40)
    assert len(refs) == 2
    assert refs[0]["quality_passed"] is True
    assert refs[0]["summary"]
    assert len(refs[0]["summary"]) <= 40
    assert refs[1]["quality_passed"] is False
    assert refs[1]["summary"] == ""
    assert refs[1]["issues"] == ["正文为空或过短(4字符)"]
    assert refs[1]["demoted_label"] == "正文过短"
