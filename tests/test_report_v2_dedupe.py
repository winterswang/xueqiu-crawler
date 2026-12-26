#!/usr/bin/env python3
"""T2-1 单元测试：去重/啰嗦 5+3 规则（DD-1/2/3/5 + LN-1/LN-2）与 metrics 验收计算。"""

from __future__ import annotations

import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_PROJECT_ROOT))
sys.path.insert(0, str(_PROJECT_ROOT / "scripts"))

from report_v2.dedupe import (  # noqa: E402
    HEADER_RISK_POINTER,
    apply_dedupe_rules,
    apply_dedupe_rules_with_hits,
    clean_filler_text,
    compute_report_metrics,
    group_worth_reading_by_event,
    is_empty_spin_text,
    split_long_paragraph,
)
from report_v2.schema import ArticleResultV2  # noqa: E402


def _item(
    aid: str,
    *,
    author: str = "作者A",
    priority: str = "worth_reading",
    score: int = 55,
    importance: int = 3,
    event_key: str = "",
    summary: str = "摘要一句话",
    core_points=None,
    deep_analysis=None,
    quality_passed: bool = True,
    truncated: bool = False,
) -> ArticleResultV2:
    da = deep_analysis or {
        "key_risks": "融资成本抬升侵蚀利润率。",
        "outlook": "跟踪下半年交付与账期落地。",
    }
    return ArticleResultV2(
        id=f"100_{aid}",
        uid="100",
        article_id=aid,
        author=author,
        title=f"真标题{aid}",
        url=f"https://xueqiu.com/100/{aid}",
        word_count=3000,
        truncated=truncated,
        quality_passed=quality_passed,
        priority=priority,
        score=score,
        importance=importance,
        event_key=event_key,
        summary=summary,
        reference_summary=summary[:40],
        core_points=core_points or ["核心观点一：估值具备安全边际。"],
        key_risks=da.get("key_risks", ""),
        outlook=da.get("outlook", ""),
        deep_analysis=da,
    )


# ── LN-1 套话清理 ───────────────────────────────────────────────────────


def test_ln1_clean_filler_text_removes_boilerplate_and_disclaimer():
    raw = (
        "综上所述，SpaceX 2500亿采购存在融资缺口。"
        "需要注意的是，租金若腰斩将拉长回本期。"
        "以上内容仅供参考，不构成投资建议。"
    )
    cleaned = clean_filler_text(raw)
    assert "综上所述" not in cleaned
    assert "需要注意的是" not in cleaned
    assert "不构成投资建议" not in cleaned
    assert "SpaceX 2500亿采购存在融资缺口" in cleaned
    assert "租金若腰斩将拉长回本期" in cleaned


def test_ln1_removes_ai_meta_description():
    raw = "本文主要分析了量子计算六条技术路线。作为AI助手，我为您整理如下。希望对您有所帮助！"
    cleaned = clean_filler_text(raw)
    assert "本文主要分析了" not in cleaned
    assert "作为AI" not in cleaned
    assert "希望对您有所帮助" not in cleaned


# ── LN-2 空转段省略 + 长段拆分 ──────────────────────────────────────────


def test_ln2_empty_spin_detection_and_removal():
    assert is_empty_spin_text("本文并非公司研究，未涉及具体公司管理层。")
    assert is_empty_spin_text(
        "本文为行业深度梳理，未涉及具体公司管理层，无法对管理层直接定级。"
    )
    assert not is_empty_spin_text("中海油资本开支纪律强，桶油成本压在30美元以下。")

    it = _item(
        "1",
        deep_analysis={
            "industry_logic": "行业供给受限，现金成本曲线陡峭。",
            "management": "本文为行业深度梳理，未涉及具体公司管理层，无法对管理层直接定级。",
            "key_risks": "煤价上涨压缩利润空间。",
        },
    )
    cleaned_items, _groups, hits = apply_dedupe_rules_with_hits([it])
    assert "management" not in cleaned_items[0].deep_analysis
    assert "industry_logic" in cleaned_items[0].deep_analysis
    assert hits["ln2_empty_dims_dropped"] >= 1
    # 兼容 2 元组默认返回与 return_hits=True 3 元组返回
    c2, g2 = apply_dedupe_rules([it])
    assert len(c2) == 1 and isinstance(g2, list)
    c3, g3, h3 = apply_dedupe_rules([it], return_hits=True)
    assert len(c3) == 1 and isinstance(g3, list) and "dd5_event_groups_merged" in h3


def test_ln2_split_long_paragraph_preserves_all_text():
    s1 = "第一句阐述中海油的低成本长久期资源属性，桶油主要成本常年压在三十美元以下且具备稳定储采比与内生产量增长空间。"
    s2 = "第二句对比中国宏桥在四千五百万吨产能天花板下的垂直一体化制造壁垒、原料自给闭环优势与行业成本曲线左端位置。"
    s3 = "第三句分析两家公司在资本开支强度、自由现金流转化率、负债压降节奏以及分红比例上限方面的根本差异。"
    s4 = "第四句指出宏桥自备煤电受动力煤价与碳成本冲击的历史教训以及云南水电和绿电替代进度的不确定性。"
    s5 = "第五句总结长线视角下中海油内生产量增长与央企治理透明度带来的复利优势更突出。"
    long_para = s1 + s2 + s3 + s4 + s5
    assert len(long_para) > 220

    split = split_long_paragraph(long_para, max_chars=120)
    parts = split.split("\n\n")
    assert len(parts) >= 2
    assert all(len(p) <= 150 for p in parts)
    # 纯排版不丢字
    assert "".join(parts) == long_para


# ── DD-5 同事件合并 ─────────────────────────────────────────────────────


def test_dd5_event_key_merges_worth_reading_and_dedupes_core_points():
    it1 = _item(
        "1",
        author="作者甲",
        priority="worth_reading",
        score=58,
        event_key="NVDA/export_control",
        summary="出口管制延伸至存量设备运维环节",
        core_points=[
            "管制对象从新设备延伸至存量光刻机维修校准与升级服务。",
            "阿斯麦后市场服务收入占总营收29%，掐住运维等于握住存量产能开关。",
        ],
    )
    it2 = _item(
        "2",
        author="作者乙",
        priority="worth_reading",
        score=46,
        event_key="nvda/export_control",  # 大小写无关归并
        summary="存量设备维保受限将拉长国产验证周期",
        core_points=[
            "管制对象从新设备延伸至存量光刻机维修校准与升级服务",  # 与 it1 相似度 > 0.8
            "国内量检测与涂胶显影国产化率仍低于10%，验证周期成为主要瓶颈。",
        ],
    )
    # 必读同 event_key 不应合并
    it_must = _item(
        "3",
        author="海豚研究君",
        priority="must_read",
        score=75,
        event_key="NVDA/export_control",
        summary="必读保持逐篇独立展示",
    )

    groups = group_worth_reading_by_event([it1, it2, it_must], sim_threshold=0.8)
    assert len(groups) == 1
    g = groups[0]
    assert g["primary_id"] == "100_1"
    assert g["merged_ids"] == ["100_2"]
    assert g["article_ids"] == ["100_1", "100_2"]
    assert it2.merged_into == "100_1"
    assert it2.demoted_reason == "event_merged"
    assert "event_merged" in it2.demoted_reasons
    assert it_must.merged_into is None
    # 重复 core_point 被折叠，仅保留增量观点
    assert len(it2.core_points) == 1
    assert "量检测" in it2.core_points[0]


# ── DD-1 / DD-2 / DD-3 与 metrics 计算 ──────────────────────────────────


def test_metrics_on_clean_v2_markdown_passes_all_targets():
    it1 = _item(
        "1",
        author="海豚研究君",
        priority="must_read",
        score=72,
        summary="SpaceX 2500亿买英伟达芯片赌算力，短期双赢但长尾风险自担",
        deep_analysis={
            "business_quality": "重资产算力租赁模式，靠三成芯片折扣与低建造成本拿到高毛利。",
            "key_risks": "1650亿美元融资缺口推升财务成本；租金腰斩将拉长回本期至3.5年。",
            "outlook": "跟踪双方是否官宣折扣与账期条款。",
        },
    )
    it2 = _item(
        "2",
        author="永庆好公司",
        priority="reference",
        score=20,
        summary="产业均存在投入与释放周期",
        quality_passed=True,
    )

    v2_md = f"""# 📊 价值投资日报 · 2026-12-25（周五）

> **覆盖声明**：启用账号 17/17 有结果 · 新增 2 篇 · 有效 2 · 必读 1 · 值得关注 0 · 参考 1

## 三、📌 今日核心观点速览

### 🔴 核心观点

- **海豚研究君**「SpaceX(SPCX)、英伟达(NVDA)」：{it1.summary} [原文]({it1.url})

### ⚠️ 风险与机会

- {HEADER_RISK_POINTER}

## 四、文章详情

### 🔴 必读

#### 1. 2500亿扫货英伟达！SpaceX算力豪赌能成吗？

- **作者**：海豚研究君 · **发布**：12-24 15:50 · **链接**：{it1.url}
- **相关股票**：SpaceX(SPCX), 英伟达(NVDA)

**核心观点：**
  1. 采购规模与10GW目标基本对得上，隐含约三成折扣，英伟达押注单一客户锁定明年出货确定性。
  2. 资金缺口约1650亿美元是最大硬约束，账期与外部融资利率决定回报能否兑现。

**深度评价：**

📍 **商业模式**
  {it1.deep_analysis['business_quality']}

⚠️ **关键风险**
  {it1.deep_analysis['key_risks']}

🔭 **后续关注**
  {it1.deep_analysis['outlook']}

### 🔵 参考

1. [都是周期]({it2.url})（永庆好公司）— {it2.reference_summary}

## 附录：数据质量与生成信息
*分析模型：deepseek-v4-1-flash-260910*
"""

    metrics = compute_report_metrics(
        v2_md,
        [it1, it2],
        {"total_calls": 2, "input_tokens": 5000, "output_tokens": 1200},
        model_name="deepseek-v4-1-flash-260910",
    )

    assert metrics["duplicate_char_ratio"] <= 0.03
    assert metrics["repeated_long_sentences"] <= 2
    assert metrics["summary_occurrences"] == 1
    assert metrics["summary_line_count"] == 0
    assert metrics["detail_summary_occurrences"] == 0
    assert metrics["header_risk_same_source"] == 0
    assert metrics["model_name_count"] == 1
    assert metrics["analysis_header_count"] == 0
    assert metrics["title_truncated_ratio"] == 0.0
    assert metrics["template_empty_dims"] == 0
    assert metrics["must_read_authors"] == {"海豚研究君": 1}
    assert metrics["reference_valid_total"] == 1
    assert metrics["reference_valid_with_summary"] == 1
    assert metrics["tokens_in"] == 5000
    assert metrics["tokens_out"] == 1200


def test_metrics_detects_v1_baseline_issues_on_2026_12_25():
    """回归基线：对 12-25 旧 V1 日报跑 metrics，能准确暴露出已知的重复/截断/模型名问题。"""
    report_path = _PROJECT_ROOT / "data" / "daily_reports" / "2026-12-25.md"
    if not report_path.exists():
        return
    old_md = report_path.read_text(encoding="utf-8")

    # 构造 12-25 两篇必读的关键风险与摘要供同源检测
    sample_items = [
        _item(
            "422186884",
            author="海豚研究君",
            priority="must_read",
            summary="SpaceX 2500亿买英伟达芯片赌算力，短期双赢但长尾风险自担",
            deep_analysis={
                "key_risks": "第一是融资风险：约1650亿美元缺口需靠债市或股权解决，若利率上行或信用环境收紧，8.3%的融资成本还会抬升，直接侵蚀约57%的息后利润率。"
            },
        ),
        _item(
            "422182784",
            author="吉吉Queen",
            priority="must_read",
            summary="宏桥赚当下高股息，海油赚长期复利，长线海油胜出",
            deep_analysis={
                "key_risks": "第一是供给端变量：印尼新增电解铝产能虽受煤电审批、港口基建与欧盟CBAM碳税制约，但其1750-1900美元/吨现金成本已与国内第一梯队持平"
            },
        ),
    ]

    metrics = compute_report_metrics(
        old_md, sample_items, model_name="deepseek-v4-1-flash-260910"
    )
    assert metrics["summary_line_count"] >= 6
    assert metrics["summary_occurrences"] >= 2
    assert metrics["header_risk_same_source"] >= 2
    assert metrics["model_name_count"] >= 7
    assert metrics["analysis_header_count"] >= 6
    assert metrics["title_truncated_ratio"] > 0.5
    assert metrics["template_empty_dims"] >= 1


def test_meta_line_ratio_new_caliber_excludes_required_lines():
    """V2.1 C 新口径：必需行（作者/相关股票/可核数据/文末元信息）不计入 meta_line_ratio。"""
    md = (
        "- **作者**：某作者 · **发布**：08:00 · **链接**：https://xueqiu.com/1/1\n"
        "- **相关股票**：腾讯控股(00700.HK)\n"
        "- **可核数据**：营收 100 亿\n"
        "正文内容若干，作为非元信息正文行存在。\n"
        "*报告生成时间：2026-12-26 08:00:00*\n"
        "*分析模型：deepseek-v4-1-flash-260910*\n"
        "*爬取状态：✅ 全部成功*\n"
        "*新增文章：5 篇*\n"
    )
    m = compute_report_metrics(md, [], model_name="deepseek-v4-1-flash-260910")
    assert m["meta_line_ratio"] == 0.0
    assert m["meta_required_ratio"] > 0.0
    assert m["model_name_count"] == 1


def test_meta_line_ratio_new_caliber_counts_redundant_lines():
    """V2.1 C 新口径：冗余元信息行（字数/评分/`**总结**：`/`**…分析：**`）计入 meta_line_ratio。"""
    md = (
        "- **字数**：3000\n"
        "- **评分**：72\n"
        "**总结**：这是篇末总结\n"
        "**深度 分析：**\n"
        "正文内容若干，作为非元信息正文行存在。\n"
    )
    m = compute_report_metrics(md, [], model_name="deepseek-v4-1-flash-260910")
    # 4 条冗余元信息行 / 5 行非空 = 0.8
    assert m["meta_line_ratio"] == 0.8
    assert m["meta_required_ratio"] == 0.0
    assert m["analysis_header_count"] == 1
    assert m["summary_line_count"] == 1
