#!/usr/bin/env python3
"""T1-5 单元测试：Pass1 prompt 3 字段 + 删 sentiment + 题材裁剪 + HC-02/HC-04 + 降级枚举 + 12-25 回放。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

from analyzer import ArticleAnalyzer  # noqa: E402
from report_v2.schema import (  # noqa: E402
    CATEGORY_DEEP_DIMENSIONS,
    DEMOTED_REASON_LABELS,
    load_report_v2_config,
)
from report_v2.select import (  # noqa: E402
    group_by_priority,
    no_must_read_reason,
    select_articles_v2,
)


def _make_article(
    aid: str,
    author: str = "作者A",
    title: str = "深度估值分析",
    content: str = "估值分析正文" * 200,
    uid: str = "10001",
):
    return {
        "article_id": aid,
        "user_id": uid,
        "author": author,
        "title": title,
        "content": content,
        "url": f"https://xueqiu.com/{uid}/{aid}",
        "publish_ts": "2026-12-25 07:30",
    }


def _make_result(
    *,
    priority: str = "must_read",
    total_score: int = 70,
    category: str = "公司研究",
    topic_category: str = "科技/AI/互联网",
    facts=None,
    importance: int = 4,
    event_key: str = "",
    summary: str = "核心结论摘要",
    deep_analysis=None,
    is_pnl_showoff: bool = False,
    quality_passed: bool = True,
    issues=None,
    stocks=None,
    demoted: str | None = None,
):
    if facts is None:
        facts = [
            {
                "fact": "资本开支同比下降",
                "value": "62.6",
                "unit": "%",
                "quote": "2026年上半年资本开支同比骤降62.6%",
            }
        ]
    if deep_analysis is None:
        deep_analysis = {
            "business_quality": "护城河扎实，现金流充沛。",
            "management": "资本配置审慎，分红纪律良好。",
            "key_risks": "煤价上涨压缩毛利；印尼产能投放超预期。",
            "competitive_position": "成本曲线最左端，同行难以复制。",
            "outlook": "跟踪下半年资本开支与分红落地。",
        }
    return {
        "quality_passed": quality_passed,
        "issues": issues or [],
        "priority": priority,
        "scores": {"total": total_score},
        "demoted": demoted,
        "analysis": {
            "summary": summary,
            "category": category,
            "topic_category": topic_category,
            "related_stocks": stocks if stocks is not None else ["中国宏桥(01378.HK)"],
            "verifiable_facts": facts,
            "importance": importance,
            "event_key": event_key,
            "is_pnl_showoff": is_pnl_showoff,
            "core_points": ["核心观点一：具备清晰的数据支撑和逻辑推演。"],
            "deep_analysis": deep_analysis,
        }
        if quality_passed
        else None,
    }


# ── Prompt 与保守校验 ───────────────────────────────────────────────────


def test_prompt_has_v2_fields_category_rules_and_drops_sentiment():
    analyzer = ArticleAnalyzer(api_key="", provider="minimax")
    prompt = analyzer._build_prompt(_make_article("1"))

    assert '"verifiable_facts"' in prompt
    assert '"importance"' in prompt
    assert '"event_key"' in prompt
    assert '"quote"' in prompt
    assert '"sentiment"' not in prompt
    # 题材裁剪规则
    assert "industry_logic" in prompt
    assert "macro_logic" in prompt
    assert "core_method" in prompt
    assert "investor_takeaway" in prompt
    assert "禁止输出 `management`" in prompt
    # LN-3 去套式
    assert "禁止使用「第一是/第二是」" in prompt


def test_normalize_v2_fields_conservative_degradation():
    analyzer = ArticleAnalyzer(api_key="", provider="minimax")
    raw = {
        "summary": "摘要",
        "category": "公司研究",
        "topic_category": "科技/AI/互联网",
        "sentiment": "bullish",
        "core_points": ["观点1"],
        "deep_analysis": {"business_quality": "商业模式"},
        # 故意缺 verifiable_facts / importance / event_key
    }
    norm = analyzer._normalize_v2_fields(dict(raw))
    assert "sentiment" not in norm
    assert norm["verifiable_facts"] == []
    assert norm["importance"] == 3
    assert norm["event_key"] == ""


def test_normalize_verifiable_facts_filters_bad_and_clips_quote():
    analyzer = ArticleAnalyzer(api_key="", provider="minimax")
    raw = {
        "verifiable_facts": [
            {"fact": "", "value": "10", "unit": "%", "quote": "无效空fact"},
            {"fact": "空值和空引文", "value": "", "unit": "", "quote": ""},
            {
                "fact": "采购规模",
                "value": "2500",
                "unit": "亿美元",
                "quote": "A" * 60,
            },
            "not-a-dict",
        ],
        "importance": 99,
        "event_key": " null ",
    }
    norm = analyzer._normalize_v2_fields(raw)
    assert len(norm["verifiable_facts"]) == 1
    assert len(norm["verifiable_facts"][0]["quote"]) == 40
    assert norm["importance"] == 5
    assert norm["event_key"] == ""


def test_repair_analysis_sets_conservative_v2_defaults():
    analyzer = ArticleAnalyzer(api_key="", provider="minimax")
    repaired = analyzer._repair_analysis({}, _make_article("1", title="测试文章"))
    assert repaired["verifiable_facts"] == []
    assert repaired["importance"] == 3
    assert repaired["event_key"] == ""
    assert "sentiment" not in repaired


# ── HC-02 / HC-04 / HC-01 / HC-07 选文规则 ──────────────────────────────


def test_hc02_same_author_must_read_capped_at_one_including_dolphin():
    """同账号当日必读 >1 只保留总分最高 1 篇（含 W-06 海豚研究君 ≤1）。"""
    a1 = _make_article("1", author="海豚研究君", title="SpaceX 算力采购")
    a2 = _make_article("2", author="海豚研究君", title="英伟达季报拆解")
    a3 = _make_article("3", author="海豚研究君", title="博通 ASIC 进展")

    r1 = _make_result(priority="must_read", total_score=78, importance=5)
    r2 = _make_result(priority="must_read", total_score=72, importance=4)
    r3 = _make_result(priority="must_read", total_score=78, importance=3)

    items = select_articles_v2([a1, a2, a3], [r1, r2, r3])
    grouped = group_by_priority(items)

    assert len(grouped["must_read"]) == 1
    assert grouped["must_read"][0].article_id == "1"  # 同分 importance 5 > 3
    assert len(grouped["worth_reading"]) == 2
    for demoted_item in grouped["worth_reading"]:
        assert demoted_item.demoted_reason == "account_quota"
        assert demoted_item.demoted_label() == DEMOTED_REASON_LABELS["account_quota"]


def test_hc04_must_read_requires_verifiable_facts():
    """可核数据为空时，高分文章不得进必读，降为 worth_reading(no_verifiable_data)。"""
    a1 = _make_article("1", author="作者A", title="无硬数据长文")
    a2 = _make_article("2", author="作者B", title="有硬数据长文")

    r1 = _make_result(priority="must_read", total_score=85, facts=[])
    r2 = _make_result(priority="must_read", total_score=65)

    items = select_articles_v2([a1, a2], [r1, r2])
    grouped = group_by_priority(items)

    assert [i.article_id for i in grouped["must_read"]] == ["2"]
    assert [i.article_id for i in grouped["worth_reading"]] == ["1"]
    assert grouped["worth_reading"][0].demoted_reason == "no_verifiable_data"


def test_hc01_reprint_and_hc07_pnl_showoff_regressions():
    a_rep = _make_article("1", author="慧博", title="量子科技行业深度（慧博出品）")
    a_pnl = _make_article("2", author="超级鹿鼎公", title="今年账户收益翻倍复盘")
    a_short = _make_article("3", author="永庆好公司", title="mark", content="mark")

    r_rep = _make_result(priority="must_read", total_score=92)
    r_pnl = _make_result(priority="worth_reading", total_score=50, is_pnl_showoff=True)
    r_short = _make_result(
        priority="reference",
        quality_passed=False,
        issues=["正文为空或过短(4字符)"],
    )

    items = select_articles_v2([a_rep, a_pnl, a_short], [r_rep, r_pnl, r_short])
    by_id = {i.article_id: i for i in items}

    assert by_id["1"].priority == "worth_reading"
    assert by_id["1"].demoted_reason == "reprint"
    assert by_id["2"].priority == "reference"
    assert by_id["2"].demoted_reason == "pnl_showoff"
    assert by_id["3"].priority == "reference"
    assert by_id["3"].demoted_reason == "short_post"


def test_no_must_read_reason_explains_demotions():
    a1 = _make_article("1", author="慧博", title="行业研报")
    a2 = _make_article("2", author="作者B", title="无数据长文")
    r1 = _make_result(priority="must_read", total_score=80)
    r2 = _make_result(priority="must_read", total_score=70, facts=[])

    items = select_articles_v2([a1, a2], [r1, r2])
    reason = no_must_read_reason(items)
    assert reason is not None
    assert "转载/汇编" in reason
    assert "无硬数据" in reason


# ── 按题材裁剪维度（消除模板空转） ──────────────────────────────────────


def test_category_deep_dimension_pruning_eliminates_empty_spin():
    """行业分析不含 management；宏观经济/投资理念不含商业模式/管理层/竞争格局。"""
    a_ind = _make_article("1", author="慧博", title="量子科技行业深度")
    r_ind = _make_result(
        priority="worth_reading",
        category="行业分析",
        deep_analysis={
            "industry_logic": "六条技术路线并行，商业化处早期。",
            "management": "本文为行业深度梳理，未涉及具体公司管理层。",
            "competitive_position": "海外巨头在容错硬件领先。",
            "key_risks": "路线未收敛导致沉没成本风险。",
            "outlook": "跟踪 2027-2029 容错里程碑。",
        },
    )

    a_macro = _make_article("2", author="宏观作者", title="结汇潮与金融强国")
    r_macro = _make_result(
        priority="worth_reading",
        category="宏观经济",
        deep_analysis={
            "core_logic": "贸易顺差结汇节奏影响汇率弹性。",
            "business_quality": "本文并非公司研究。",
            "management": "本文未涉及管理层。",
            "key_risks": "外需回落与利差变化。",
            "outlook": "观察季度结汇率变化。",
        },
    )

    a_phil = _make_article("3", author="慧博", title="彼得林奇十条忠告")
    r_phil = _make_result(
        priority="worth_reading",
        category="投资理念",
        deep_analysis={
            "core_method": "聚焦所持有公司基本面，忽略宏观噪音。",
            "investor_takeaway": "高估值与衰退业务叠加时切忌盲目补仓。",
            "business_quality": "本文并非公司研究。",
            "management": "不适用。",
            "key_risks": "线性外推与锚定历史高价。",
        },
    )

    items = select_articles_v2([a_ind, a_macro, a_phil], [r_ind, r_macro, r_phil])
    by_id = {i.article_id: i for i in items}

    # 行业分析：2 个深评维（key_risks/outlook 顶层独立），无 management
    assert "management" not in by_id["1"].deep_analysis
    assert "key_risks" not in by_id["1"].deep_analysis
    assert by_id["1"].key_risks == "路线未收敛导致沉没成本风险。"
    assert by_id["1"].outlook == "跟踪 2027-2029 容错里程碑。"
    assert set(by_id["1"].deep_analysis.keys()) <= {
        k for k, _, _ in CATEGORY_DEEP_DIMENSIONS["行业分析"]
    }
    # 宏观经济：deep_analysis 仅 macro_logic（key_risks/outlook 顶层独立）
    assert set(by_id["2"].deep_analysis.keys()) == {"macro_logic"}
    assert by_id["2"].key_risks == "外需回落与利差变化。"
    assert by_id["2"].outlook == "观察季度结汇率变化。"
    # 投资理念：deep_analysis 仅 core_method / investor_takeaway（key_risks 顶层独立）
    assert set(by_id["3"].deep_analysis.keys()) == {
        "core_method",
        "investor_takeaway",
    }
    assert by_id["3"].key_risks == "线性外推与锚定历史高价。"


def test_replay_2026_12_25_articles_selection_and_zero_empty_spin():
    """用 2026-12-25 真实索引样本回放：验证题材空转=0、必读分布合理（同作者≤1、慧博封顶）。"""
    index_path = _PROJECT_ROOT / "data" / "index.json"
    if not index_path.exists():
        return
    idx_data = json.loads(index_path.read_text(encoding="utf-8"))
    day_entries = [
        v
        for v in (idx_data.get("articles") or {}).values()
        if str(v.get("crawl_time", "")).startswith("2026-12-25")
    ]
    assert len(day_entries) >= 10

    # 为 12-25 样本构造贴近实测的分析结果回放（不调远端 LLM）
    articles = []
    results = []
    for entry in day_entries:
        aid = str(entry.get("article_id", ""))
        author = entry.get("author", "")
        title = entry.get("title", "")
        art = {
            "article_id": aid,
            "user_id": str(entry.get("user_id", "")),
            "author": author,
            "title": title,
            "content": "x" * 3000 if aid not in {"422205957", "422158373"} else "short",
            "url": f"https://xueqiu.com/{entry.get('user_id', '')}/{aid}",
        }
        articles.append(art)
        if aid == "422186884":  # 海豚 SpaceX
            results.append(
                _make_result(
                    priority="must_read",
                    total_score=72,
                    category="公司研究",
                    stocks=["SpaceX(SPCX)", "英伟达(NVDA)"],
                    summary="SpaceX 2500亿买英伟达芯片赌算力，短期双赢但长尾风险自担",
                )
            )
        elif aid == "422182784":  # 吉吉Queen 宏桥 vs 海油
            results.append(
                _make_result(
                    priority="must_read",
                    total_score=62,
                    category="公司研究",
                    stocks=[
                        "中国宏桥(01378.HK)",
                        "中国海洋石油(00883.HK)",
                        "宏桥控股(002379.SZ)",
                    ],
                    summary="宏桥赚当下高股息，海油赚长期复利，长线海油胜出",
                )
            )
        elif aid == "422192206":  # 慧博 量子科技（行业分析，转载封顶）
            results.append(
                _make_result(
                    priority="must_read",
                    total_score=92,
                    category="行业分析",
                    stocks=["IBM(IBM)", "IonQ(IONQ)", "谷歌(GOOGL)"],
                    summary="六路线并行未收敛，2027-2029进入容错验证期",
                    deep_analysis={
                        "business_quality": "硬件重研发，软件云平台偏生态入口。",
                        "management": "本文为行业深度梳理，未涉及具体公司管理层。",
                        "competitive_position": "海外主导容错硬件与基准标准。",
                        "key_risks": "技术路线未收敛与商业化延后风险。",
                        "outlook": "2027-2029 容错里程碑。",
                    },
                )
            )
        elif aid == "422192221":  # 慧博 彼得林奇（投资理念）
            results.append(
                _make_result(
                    priority="worth_reading",
                    total_score=52,
                    category="投资理念",
                    stocks=["麦当劳(MCD)", "沃尔玛(WMT)"],
                    summary="投资只需理解所持公司，忽略宏观与大盘",
                    deep_analysis={
                        "core_method": "理解公司基本面而非预测宏观。",
                        "investor_takeaway": "警惕十种危险说法。",
                        "management": "本文并非公司研究，未评价管理层。",
                        "key_risks": "高估值与护城河瓦解不可逆。",
                    },
                )
            )
        elif aid in {"422205957", "422158373"}:
            results.append(
                _make_result(
                    priority="reference",
                    quality_passed=False,
                    issues=["正文为空或过短(4字符)"],
                )
            )
        else:
            results.append(
                _make_result(
                    priority="reference",
                    total_score=25,
                    category="投资理念",
                    stocks=[],
                    facts=[],
                    summary=f"{author}的简短投资思考",
                )
            )

    cfg = load_report_v2_config()
    selected = select_articles_v2(articles, results, config=cfg)
    grouped = group_by_priority(selected)

    # 必读仅海豚 + 吉吉Queen（2 篇），慧博被 HC-01 封顶，同作者 ≤1
    assert len(grouped["must_read"]) == 2
    must_authors = [i.author for i in grouped["must_read"]]
    assert len(must_authors) == len(set(must_authors))
    assert "慧博" not in must_authors

    # 题材空转=0：所有非公司研究均无 management 字段
    for item in selected:
        if item.category != "公司研究":
            assert "management" not in item.deep_analysis
            for val in item.deep_analysis.values():
                assert "未涉及具体公司管理层" not in val
                assert "本文并非公司研究" not in val
