"""价值投资日报 V2.0 契约测试（C-1…C-10）与 12-25 离线回放验证（T2-4）.

守卫目标：
- C-1  文件名/路径与影子隔离
- C-2  优先级分类表 4 行（push_feishu.extract_stats 精确匹配）
- C-3  四大 H3 锚点（parse_daily_report / push_feishu）
- C-4  文章块 `#### N.` + `- **链接**` 与入选段链接纯净度
- C-5  速览/风险 H3 锚点保留 + 删统计三段 + 头部风险同源=0 + _fallback_topics 可用
- C-6  文末元信息（*报告生成时间* / *分析模型*）+ _content_digest 幂等 + 模型名计数 ≤1
- C-7  必读/值得关注各自从 1 递增 + 主题头不干扰 _section_items
- C-8  覆盖/缺片声明与影子语义
- C-9  parse_daily_report 排除 🔵 参考（即使参考带 summary）
- C-10 纯标准 Markdown（无原始 HTML 标签、嵌套列表 ≤2 层）
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import parse_daily_report as pdr  # noqa: E402
import publish_daily_report as pub  # noqa: E402
import push_feishu as pf  # noqa: E402
from report_v2.render_md import (  # noqa: E402
    DEMOTED_REASON_LABELS,
    build_coverage_info,
    render_report_v2,
    split_long_paragraph,
)

RAW_HTML_TAG_RE = re.compile(r"</?[a-zA-Z][a-zA-Z0-9]*(?:\s[^<>]*?)?/?>")


def _sample_1225_fixture() -> list[dict]:
    """贴近 2026-12-25 真实 13 篇分布的完整 V2 样本（2 必读 + 4 值得关注 + 7 参考）."""
    return [
        {
            "id": "6249637706_422186884",
            "uid": "6249637706",
            "article_id": "422186884",
            "author": "海豚研究君",
            "title": "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？",
            "url": "https://xueqiu.com/6249637706/422186884",
            "publish_ts": "2026-12-24T15:50:00",
            "publish_time_raw": "昨天 15:50",
            "content_chars": 4939,
            "truncated": False,
            "truncated_limit": 16000,
            "quality_passed": True,
            "issues": [],
            "stocks": ["SpaceX(SPCX)", "英伟达(NVDA)", "博通(AVGO)"],
            "category": "公司研究",
            "topic_category": "科技/AI/互联网",
            "score": 72,
            "scores": {"total": 72, "content_depth": 25},
            "priority": "must_read",
            "demoted_reason": None,
            "importance": 5,
            "event_key": "NVDA/spacex_capex",
            "is_reprint": False,
            "verifiable_facts": [
                {
                    "fact": "采购英伟达芯片",
                    "value": "2500亿",
                    "unit": "美元",
                    "quote": "明年计划向英伟达采购约2500亿美元的芯片",
                },
                {
                    "fact": "2027年新增算力目标",
                    "value": "10",
                    "unit": "GW",
                    "quote": "2027年要新增10GW算力",
                },
            ],
            "summary": "SpaceX 2500亿买英伟达芯片赌算力，短期双赢但长尾风险自担",
            "core_points": [
                "采购规模与10GW目标基本匹配，按英伟达标价隐含约三成折扣，增强了明年出货确定性。",
                "10GW总投入约3200亿美元，叠加火箭和星链支出后明年资金缺口约1650亿美元，融资是硬约束。",
            ],
            "key_risks": "融资缺口约1650亿美元需债市或股权填补，若利率上行或租金腰斩，回本期拉长至3.5年。",
            "outlook": "跟踪英伟达与SpaceX是否官宣折扣与账期条款，以及2026年下半年上线后的实际签约租金。",
            "deep_analysis": {
                "business_quality": "本质是重资产算力产能出租生意，靠低买芯片与极低基建成本拿到高经营利润率，但建设期自由现金流巨额为负。",
                "management": "工程降本执行力强，但正式招股书删去了具体建设成本数字，透明度有所下降。",
                "competitive_position": "满租测算经营利润率约68%高于甲骨文34%，但优势高度依赖上游让利而非不可复制技术壁垒。",
            },
            "tokens_in": 3200,
            "tokens_out": 1500,
        },
        {
            "id": "3452146899_422182784",
            "uid": "3452146899",
            "article_id": "422182784",
            "author": "吉吉Queen",
            "title": "港股高股息印钞机中国宏桥 VS 中海油",
            "url": "https://xueqiu.com/3452146899/422182784",
            "publish_ts": "2026-12-24T15:21:00",
            "publish_time_raw": "昨天 15:21",
            "content_chars": 2778,
            "truncated": False,
            "truncated_limit": 16000,
            "quality_passed": True,
            "issues": [],
            "stocks": [
                "中国宏桥(01378.HK)",
                "中国海洋石油(00883.HK)",
                "宏桥控股(002379.SZ)",
            ],
            "category": "公司研究",
            "topic_category": "新能源/制造业",
            "score": 62,
            "scores": {"total": 62, "content_depth": 15},
            "priority": "must_read",
            "demoted_reason": None,
            "importance": 4,
            "event_key": "01378.HK/high_dividend_compare",
            "is_reprint": False,
            "verifiable_facts": [
                {
                    "fact": "中海油桶油主要成本",
                    "value": "<30",
                    "unit": "美元",
                    "quote": "桶油主要成本常年压在30美元以下",
                },
                {
                    "fact": "宏桥上半年资本开支降幅",
                    "value": "62.6%",
                    "unit": "",
                    "quote": "2026年上半年资本开支同比骤降62.6%至37.01亿元",
                },
            ],
            "summary": "宏桥赚当下高股息，海油赚长期复利，长线海油胜出",
            "core_points": [
                "中海油是低成本长久期资源，具备2.5%-3.5%内生产量增量；宏桥受国内4500万吨产能天花板约束几乎零量增。",
                "宏桥资本开支骤降具备70%以上分红潜力，但存在配股与多平台持股摊薄折价。",
            ],
            "key_risks": "印尼新增电解铝产能投产节奏超预期压制铝价；宏桥港股核心资产持股被摊薄。",
            "outlook": "跟踪宏桥下半年自由现金流与70%分红兑现，以及海油桶油成本是否守住30美元。",
            "deep_analysis": {
                "business_quality": "两家均位于全球成本曲线最左端，宏桥原料闭环但电力受煤价扰动，海油资源禀赋更稳。",
                "management": "海油央企治理透明友好；宏桥成本执行力强但先旧后新配股与A股定增带来摊薄隐忧。",
                "competitive_position": "海油成本与产量优势双稳，宏桥在绿电碳成本约束下领先幅度可能收窄。",
            },
            "tokens_in": 2600,
            "tokens_out": 1400,
        },
        {
            "id": "3966435964_422192206",
            "uid": "3966435964",
            "article_id": "422192206",
            "author": "慧博",
            "title": "量子科技行业深度：行业现状、挑战与前景、产业链及相关公司深度梳理（二）",
            "url": "https://xueqiu.com/3966435964/422192206",
            "publish_ts": "2026-12-24T16:34:00",
            "content_chars": 20374,
            "truncated": True,
            "truncated_limit": 16000,
            "quality_passed": True,
            "stocks": ["IBM(IBM)", "IonQ(IONQ)", "谷歌(GOOGL)"],
            "category": "行业分析",
            "topic_category": "科技/AI/互联网",
            "score": 92,
            "priority": "worth_reading",
            "demoted_reason": "reprint",
            "importance": 4,
            "event_key": "",
            "is_reprint": True,
            "verifiable_facts": [
                {
                    "fact": "容错验证时间窗口",
                    "value": "2027-2029",
                    "unit": "年",
                    "quote": "2027-2029进入容错验证期",
                }
            ],
            "summary": "六路线并行未收敛，2027-2029进入容错验证期，商业化仍处早期",
            "core_points": [
                "超导、离子阱、中性原子等六条技术路线并行竞争，尚未收敛。",
                "2027-2029年头部厂商进入逻辑比特容错系统交付验证窗口。",
            ],
            "key_risks": "技术路线未收敛导致前期研发投入沉没；商业化时点延后。",
            "outlook": "跟踪2027年模块互连与逻辑错误率实测数据。",
            "deep_analysis": {
                "industry_logic": "硬件重研发无稳定现金流，量子精密测量最接近常规仪器订单闭环，现阶段估值锚偏研发期权。",
                "management": "本文为行业深度梳理，未涉及具体公司管理层，无法对管理层直接定级。",
                "competitive_position": "海外掌握容错路线图与云平台生态话语权，国内优势集中在量子通信整机与专网集成。",
            },
            "tokens_in": 6800,
            "tokens_out": 1500,
        },
        {
            "id": "3966435964_422192243",
            "uid": "3966435964",
            "article_id": "422192243",
            "author": "慧博",
            "title": "美国芯片出口管制法案，到底动的是哪一环？",
            "url": "https://xueqiu.com/3966435964/422192243",
            "publish_ts": "2026-12-24T16:34:00",
            "content_chars": 2569,
            "truncated": False,
            "truncated_limit": 16000,
            "quality_passed": True,
            "stocks": ["阿斯麦(ASML)", "英伟达(NVDA)", "科创50(SH000688)"],
            "category": "行业分析",
            "topic_category": "科技/AI/互联网",
            "score": 55,
            "priority": "worth_reading",
            "demoted_reason": None,
            "importance": 4,
            "event_key": "",
            "is_reprint": True,
            "verifiable_facts": [
                {
                    "fact": "阿斯麦服务收入占比",
                    "value": "29%",
                    "unit": "",
                    "quote": "维护升级服务收入约85.4亿欧元，占总营收29%",
                }
            ],
            "summary": "管制从卖不卖芯片转向存量设备能不能修，压制的是国产替代时间表",
            "core_points": [
                "法案将已售设备维保、校准与软件升级纳入许可管理，打击存量产能运转能力。",
                "国内光刻不足1%、量检测5%-10%是最薄弱环节，替代节奏受制于产线验证周期。",
            ],
            "key_risks": "长臂管辖可能外溢至备件耗材与第三方维保；浸没式DUV规模化导入存在时间不确定性。",
            "outlook": "关注法案总统签署细则及2027年前国产浸没式DUV量产进展。",
            "deep_analysis": {
                "industry_logic": "半导体设备装机后运维服务构成高频高毛利现金流，是整条产线运转的高杠杆开关。",
                "competitive_position": "成熟制程国产替代已批量导入差距收窄，先进制程与量检测仍存在代差。",
            },
            "tokens_in": 2100,
            "tokens_out": 1100,
        },
        {
            "id": "1936609590_422238113",
            "uid": "1936609590",
            "article_id": "422238113",
            "author": "逸修1",
            "title": "关于小镇国际服流水的统一回复",
            "url": "https://xueqiu.com/1936609590/422238113",
            "publish_ts": "2026-12-25T00:04:00",
            "content_chars": 567,
            "truncated": False,
            "truncated_limit": 16000,
            "quality_passed": True,
            "stocks": ["心动公司(02400.HK)"],
            "category": "公司研究",
            "topic_category": "科技/AI/互联网",
            "score": 38,
            "priority": "worth_reading",
            "demoted_reason": None,
            "importance": 3,
            "event_key": "",
            "is_reprint": False,
            "verifiable_facts": [
                {
                    "fact": "明年流水基准预期",
                    "value": "-10%",
                    "unit": "",
                    "quote": "明年整体流水同比下滑约10%",
                }
            ],
            "summary": "游戏流水难预测，小镇火炬明年或小幅下滑约10%，需边走边看",
            "core_points": [
                "反对把游戏季度流水拍得过细，模型必须为版本更新和外部环境留出动态调整空间。",
                "国服已呈现稳定季节性，国际服未满一年需重点观察周年庆与寒假节点回流拉新。",
            ],
            "key_risks": "国际服季节性数据不足，若大节点运营不及预期，下滑幅度可能扩大至10%-20%。",
            "outlook": "观察国际服Q4到Q1季节性切换及周年庆拉新表现。",
            "deep_analysis": {
                "business_quality": "游戏长线运营轻资产高现金流，但高度依赖版本内容更新节奏。",
                "management": "文中未涉及诚信记录或资本配置，需要后续季度数据验证运营执行。",
                "competitive_position": "小镇与火炬在公司产品线中抗衰减能力较强。",
            },
            "tokens_in": 900,
            "tokens_out": 800,
        },
        {
            "id": "3966435964_422192221",
            "uid": "3966435964",
            "article_id": "422192221",
            "author": "慧博",
            "title": "彼得•林奇：股票市场10个最危险的说法和10条最珍贵的忠告",
            "url": "https://xueqiu.com/3966435964/422192221",
            "publish_ts": "2026-12-24T16:34:00",
            "content_chars": 14397,
            "truncated": False,
            "truncated_limit": 16000,
            "quality_passed": True,
            "stocks": ["麦当劳(MCD)", "沃尔玛(WMT)"],
            "category": "投资理念",
            "topic_category": "市场策略/投资理念",
            "score": 76,
            "priority": "worth_reading",
            "demoted_reason": "reprint",
            "importance": 3,
            "event_key": "",
            "is_reprint": True,
            "verifiable_facts": [],
            "summary": "投资只需理解所持公司，忽略宏观与大盘，警惕十种危险说法",
            "core_points": [
                "只买两分钟内能讲清盈利逻辑的简单公司，规避无近期盈利的远景叙事。",
                "宏观预测徒劳，个股长期回报完全取决于自身盈利基础是否持续扩张。",
            ],
            "key_risks": "高估值叠加衰退业务难以靠时间修复；价值陷阱耗费长期机会成本。",
            "outlook": "持续检验所持公司的单店/同店扩张动能是否仍在。",
            "deep_analysis": {
                "core_method": "以可理解的盈利基础为锚，跟踪2-5年后在确定性显现时出手，不必押注早期远景。",
                "investor_takeaway": "警惕股价跌多就抄底与等待回本心理，基本面走弱应果断纠错。",
            },
            "tokens_in": 5600,
            "tokens_out": 1200,
        },
        # 7 篇参考（1 无效短帖 + 1 晒收益降级 + 5 有效低分/短评含 696 字紫金铜矿）
        {
            "id": "1936609590_422205957",
            "uid": "1936609590",
            "article_id": "422205957",
            "author": "逸修1",
            "title": "眼光真准",
            "url": "https://xueqiu.com/1936609590/422205957",
            "content_chars": 64,
            "quality_passed": False,
            "issues": ["正文为空或过短(64字符)"],
            "priority": "reference",
            "summary": "",
        },
        {
            "id": "8790885129_422179533",
            "uid": "8790885129",
            "article_id": "422179533",
            "author": "超级鹿鼎公",
            "title": "年底收益与安全垫记录",
            "url": "https://xueqiu.com/8790885129/422179533",
            "content_chars": 202,
            "quality_passed": True,
            "priority": "reference",
            "demoted_reason": "pnl_showoff",
            "summary": "记录年底前账户回撤与游戏仓安全垫变化",
        },
        {
            "id": "3181890538_422175899",
            "uid": "3181890538",
            "article_id": "422175899",
            "author": "林文丰",
            "title": "黄峥早年谈电商代运营与游戏公司经历",
            "url": "https://xueqiu.com/3181890538/422175899",
            "content_chars": 332,
            "quality_passed": True,
            "priority": "reference",
            "stocks": ["拼多多(PDD)"],
            "summary": "回顾黄峥早期创业阶段聚焦用户需求与变现效率的思考",
        },
        {
            "id": "6865675576_422236891",
            "uid": "6865675576",
            "article_id": "422236891",
            "author": "永庆好公司",
            "title": "都是周期，因为有投入周期、释放周期、再投入周期",
            "url": "https://xueqiu.com/6865675576/422236891",
            "content_chars": 481,
            "quality_passed": True,
            "priority": "reference",
            "summary": "企业经营绕不开投入、释放与再投入的资本开支周期",
        },
        {
            "id": "6865675576_422158373",
            "uid": "6865675576",
            "article_id": "422158373",
            "author": "永庆好公司",
            "title": "mark",
            "url": "https://xueqiu.com/6865675576/422158373",
            "content_chars": 498,
            "quality_passed": True,
            "priority": "reference",
            "summary": "收藏记录一条关于商业周期的行业笔记线索",
        },
        {
            "id": "4111857140_422164234",
            "uid": "4111857140",
            "article_id": "422164234",
            "author": "山行",
            "title": "减少公开争论，专注微信群交流与AI对话",
            "url": "https://xueqiu.com/4111857140/422164234",
            "content_chars": 323,
            "quality_passed": True,
            "priority": "reference",
            "summary": "作者表达减少雪球公开互动、转向深度私域与AI交流的态度",
        },
        {
            "id": "3452146899_422143919",
            "uid": "3452146899",
            "article_id": "422143919",
            "author": "吉吉Queen",
            "title": "巨龙铜矿再增储580万吨：单吨对价摊薄至245元，三期剑指500亿利润",
            "url": "https://xueqiu.com/3452146899/422143919",
            "content_chars": 696,
            "quality_passed": True,
            "priority": "reference",
            "stocks": ["紫金矿业(SH601899)", "藏格矿业(SZ000408)"],
            "summary": "巨龙铜矿零矿权成本增储580万吨铜，三期年产铜目标60-65万吨",
        },
    ]


# ── C-1…C-10 契约全检 ───────────────────────────────────────────────────


def test_contracts_c1_to_c10_on_1225_replay(tmp_path: Path):
    """用 12-25 样本完整验证 C-1…C-10 及全部质量硬指标."""
    articles = _sample_1225_fixture()
    crawl_stats = {
        "date": "2026-12-25",
        "total_users": 17,
        "successful": 17,
        "failed": 0,
        "new_articles": 13,
        "blocked_articles": 0,
    }
    accounts_info = {
        "enabled_accounts": 17,
        "disabled_accounts": 2,
        "disabled_account_names": ["MZInvest", "用户1425236713"],
    }
    md, payload = render_report_v2(
        articles,
        date="2026-12-25",
        model_name="deepseek-v4-1-flash-260910",
        crawl_stats=crawl_stats,
        accounts_info=accounts_info,
        llm_stats={"llm_calls": 12, "tokens_in": 21200, "tokens_out": 7500},
        analysis_seconds=68.4,
        data_cutoff="08:14",
        generated_at=datetime(2026, 12, 25, 8, 14, 30),
    )

    # C-1: 落盘路径与 json sidecar
    out_dir = tmp_path / "daily_reports"
    out_dir.mkdir()
    md_path = out_dir / "2026-12-25.md"
    json_path = out_dir / "2026-12-25.json"
    md_path.write_text(md, encoding="utf-8")
    json_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    assert md_path.exists() and md_path.stat().st_size >= 1000
    assert json_path.exists()

    # C-2: 优先级表 4 行与 push_feishu.extract_stats 一致（兼容 V2 新增 coverage/data_cutoff 字段）
    stats = pf.extract_stats(md)
    assert {
        k: stats[k] for k in ("must_read", "worth_reading", "market_news", "reference")
    } == {
        "must_read": 2,
        "worth_reading": 4,
        "market_news": 0,
        "reference": 7,
    }
    if "coverage" in stats:
        assert stats["coverage"] == "17/17"
        assert stats["data_cutoff"] == "08:14"
        assert stats["has_gap"] is False
    assert payload["counts"]["must_read"] == 2
    assert payload["counts"]["worth_reading"] == 4
    assert payload["counts"]["reference"] == 7

    # C-3: H3 锚点存在
    assert "### 🔴 必读" in md
    assert "### 🟡 值得关注" in md
    assert "### 🔵 参考" in md

    # C-4 & C-9: parse_daily_report 精确提取 6 篇入选，严格排除 7 篇参考
    selected = pdr.extract_selected_articles("2026-12-25", report_dir=out_dir)
    assert len(selected) == 6
    selected_ids = {(s["user_id"], s["post_id"]) for s in selected}
    assert ("6249637706", "422186884") in selected_ids
    assert ("3452146899", "422182784") in selected_ids
    assert ("3452146899", "422143919") not in selected_ids  # 参考段绝不入选
    assert ("1936609590", "422205957") not in selected_ids

    # C-4: push_feishu.extract_must_read 拿到真标题
    must_titles = pf.extract_must_read(md)
    assert len(must_titles) == 2
    assert "2500 亿扫货英伟达" in must_titles[0]
    assert "中国宏桥 VS 中海油" in must_titles[1]

    # C-5: 速览/风险 H3 锚点保留、统计三段已删除、头部风险同源=0、_fallback_topics 可用
    assert "### 🔴 核心观点" in md
    assert "### ⚠️ 风险与机会" in md
    assert "- → 见各篇「关键风险」。" in md
    assert "### 🆕 关注方向" not in md
    assert "### 👤 大V今日动态" not in md
    assert "## 五、今日总结" not in md
    assert "**总结**：" not in md
    assert "**deepseek-v4-1-flash-260910 分析：**" not in md
    fallback = pf._fallback_topics(md)
    assert fallback and len(fallback) >= 10

    # C-6: 文末元信息 + _content_digest 幂等 + 模型名计数 == 1
    assert "*报告生成时间：2026-12-25 08:14:30*" in md
    assert "*分析模型：deepseek-v4-1-flash-260910*" in md
    assert md.count("deepseek-v4-1-flash-260910") == 1
    md_later, _ = render_report_v2(
        articles,
        date="2026-12-25",
        model_name="deepseek-v4-1-flash-260910",
        crawl_stats=crawl_stats,
        accounts_info=accounts_info,
        llm_stats={"llm_calls": 12, "tokens_in": 21200, "tokens_out": 7500},
        analysis_seconds=68.4,
        data_cutoff="08:14",
        generated_at=datetime(2026, 12, 25, 8, 19, 59),
    )
    assert pub._content_digest(md) == pub._content_digest(md_later)

    # C-7: 必读与值得关注各自从 1 递增；主题头不干扰 _section_items
    mr_h4 = re.findall(
        r"^#### (\d+)\.", md.split("### 🔴 必读")[1].split("### 🟡 值得关注")[0], re.M
    )
    wr_h4 = re.findall(
        r"^#### (\d+)\.", md.split("### 🟡 值得关注")[1].split("### 🔵 参考")[0], re.M
    )
    assert mr_h4 == ["1", "2"]
    assert wr_h4 == ["1", "2", "3", "4"]
    extracted_titles = pf._extract_article_titles(md)
    assert len(extracted_titles) == 6
    assert not any("科技/AI/互联网" in t for t in extracted_titles)

    # C-10: 无任何原始 HTML 标签 + 列表嵌套 ≤2 层
    assert RAW_HTML_TAG_RE.search(md) is None
    for line in md.splitlines():
        if re.match(r"^\s*[-*]\s+", line):
            indent = len(line) - len(line.lstrip(" "))
            assert indent <= 4, f"嵌套过深: {line!r}"

    # N-2: 必读=2 时自动从值得关注补足 1 条，今日要点总计 3 条（带链接、2 空格缩进、不重复）
    assert len(payload["top_points"]) == 3
    assert [p["priority"] for p in payload["top_points"]] == [
        "must_read",
        "must_read",
        "worth_reading",
    ]
    assert [p["backfilled"] for p in payload["top_points"]] == [False, False, True]
    top_sec = md.split("## 一、今日要点")[1].split("## 二、优先级分类")[0]
    top_ol_lines = [ln for ln in top_sec.splitlines() if re.match(r"^  \d+\.\s+", ln)]
    assert len(top_ol_lines) == 3
    assert all("[原文](https://xueqiu.com/" in ln for ln in top_ol_lines)
    assert "【值得关注】" in top_ol_lines[2]

    # 质量指标达标断言（对齐 Go/No-Go #3）
    m = payload["metrics"]
    assert m["title_truncated_ratio"] <= 0.10
    assert m["duplicate_char_ratio"] <= 0.03
    assert m["summary_occurrences"] == 1
    assert m["head_risk_same_source_count"] == 0
    assert m["model_name_count"] == 1
    assert m["reference_summary_render_ratio"] == 1.0
    assert m["template_empty_dims"] == 0
    assert m["truncated_articles"] == 1
    assert "原文 20,374 字，分析基于前 16,000 字" in md

    # 市场覆盖 & 热门股票口径（T1-2）
    assert set(payload["markets"]) == {"美股", "港股", "A股"}
    assert payload["hot_stocks"][0]["stock"] == "英伟达(NVDA)"
    assert payload["hot_stocks"][0]["count"] == 2

    # 题材裁剪：量子科技（行业分析）不渲染空转管理层段；彼得林奇（投资理念）用核心方法/启示
    detail_sec = md.split("## 四、文章详情")[1]
    quantum_block = detail_sec.split("量子科技行业深度")[1].split("美国芯片出口管制")[0]
    assert "👔 管理层" not in quantum_block
    assert "无法对管理层直接定级" not in quantum_block
    assert "🧭 行业逻辑" in quantum_block
    lynch_block = detail_sec.split("彼得•林奇")[1].split("### 🔵 参考")[0]
    assert "💡 核心方法" in lynch_block
    assert "🎯 对投资者的启示" in lynch_block

    # 参考段有效文章 100% 渲染 summary
    ref_sec = md.split("### 🔵 参考")[1].split("## 附录")[0]
    assert "巨龙铜矿零矿权成本增储580万吨铜" in ref_sec
    assert "正文为空或过短(64字符)" in ref_sec
    assert DEMOTED_REASON_LABELS["pnl_showoff"] in ref_sec


def test_dd5_same_event_grouping_and_summary_once(tmp_path: Path):
    """DD-5：同 event_key 的值得关注文章合并为一块（主篇完整 + 附属篇一行），且两者仍入选."""
    articles = [
        {
            "id": "100_1",
            "uid": "100",
            "article_id": "1",
            "author": "作者甲",
            "title": "英伟达出口管制主分析",
            "url": "https://xueqiu.com/100/1",
            "publish_ts": "2026-12-24T10:00:00",
            "quality_passed": True,
            "stocks": ["英伟达(NVDA)"],
            "category": "行业分析",
            "topic_category": "科技/AI/互联网",
            "score": 55,
            "priority": "worth_reading",
            "event_key": "NVDA/export_control",
            "summary": "主篇总结：管制延伸至存量维保环节",
            "core_points": ["主篇观点：存量设备维保成为关键约束。"],
            "key_risks": "长臂管辖扩大。",
            "outlook": "跟踪细则。",
            "deep_analysis": {"industry_logic": "后市场服务黏性极强。"},
        },
        {
            "id": "200_2",
            "uid": "200",
            "article_id": "2",
            "author": "作者乙",
            "title": "从供应链视角看美芯片管制",
            "url": "https://xueqiu.com/200/2",
            "publish_ts": "2026-12-24T11:00:00",
            "quality_passed": True,
            "stocks": ["英伟达(NVDA)"],
            "category": "行业分析",
            "topic_category": "科技/AI/互联网",
            "score": 42,
            "priority": "worth_reading",
            "event_key": "NVDA/export_control",
            "summary": "附属篇总结：国产设备验证周期拉长至半年以上",
            "core_points": ["附属观点：验证周期占产线产能。"],
            "key_risks": "替代节奏不及预期。",
            "outlook": "看量产交付。",
            "deep_analysis": {"industry_logic": "验证门槛高。"},
        },
        # 补足有效文章到 ≥4 篇，使该用例处于正常日模式（非薄日），完整检验 DD-5 事件合并块
        {
            "id": "300_3",
            "uid": "300",
            "article_id": "3",
            "author": "作者丙",
            "title": "港股消费估值复盘",
            "url": "https://xueqiu.com/300/3",
            "publish_ts": "2026-12-24T12:00:00",
            "quality_passed": True,
            "stocks": ["腾讯控股(00700.HK)"],
            "category": "公司研究",
            "topic_category": "消费/零售",
            "score": 40,
            "priority": "worth_reading",
            "summary": "港股龙头自由现金流收益率仍具吸引力",
            "core_points": ["现金流回购提供估值底部支撑。"],
            "deep_analysis": {"business_quality": "现金牛业务稳定。"},
        },
        {
            "id": "400_4",
            "uid": "400",
            "article_id": "4",
            "author": "作者丁",
            "title": "宏观利率走势观察",
            "url": "https://xueqiu.com/400/4",
            "publish_ts": "2026-12-24T13:00:00",
            "quality_passed": True,
            "stocks": [],
            "category": "宏观经济",
            "topic_category": "金融/地产/宏观",
            "score": 35,
            "priority": "worth_reading",
            "summary": "美债长端收益率维持高位压制远期估值",
            "core_points": ["长端利率锚决定成长股贴现率。"],
            "deep_analysis": {"macro_logic": "期限溢价回升。"},
        },
    ]
    md, payload = render_report_v2(articles, date="2026-12-25")

    assert "同事件合并补充" in md
    assert "NVDA/export_control" in md
    assert md.count("主篇总结：管制延伸至存量维保环节") == 1
    assert md.count("附属篇总结：国产设备验证周期拉长至半年以上") == 1
    assert payload["metrics"]["summary_occurrences"] == 1
    assert payload["dedupe_hits"]["dd5_event_groups_merged"] == 1

    # C-4/C-9：4 篇都应被 parse_daily_report 识别为入选（含被合并的附属篇 200/2）
    daily = tmp_path / "daily_reports"
    daily.mkdir()
    (daily / "2026-12-25.md").write_text(md, encoding="utf-8")
    selected = pdr.extract_selected_articles("2026-12-25", report_dir=daily)
    assert {(s["user_id"], s["post_id"]) for s in selected} == {
        ("100", "1"),
        ("200", "2"),
        ("300", "3"),
        ("400", "4"),
    }


def test_thin_day_mode_and_must_read_empty_reason(tmp_path: Path):
    """薄日模式（有效 ≤3 篇）不展开五维详写，且 0 必读须写原因，仍满足全部契约."""
    articles = [
        {
            "id": "100_10",
            "uid": "100",
            "article_id": "10",
            "author": "林文丰",
            "title": "短评：现金流折现的纪律",
            "url": "https://xueqiu.com/100/10",
            "publish_ts": "2026-12-24T20:00:00",
            "quality_passed": True,
            "stocks": ["腾讯控股(00700.HK)"],
            "category": "投资理念",
            "topic_category": "市场策略/投资理念",
            "score": 45,
            "priority": "worth_reading",
            "demoted_reason": "no_verifiable_data",
            "summary": "坚持用自由现金流而非故事估值",
            "core_points": ["没有自由现金流支撑的高估值往往在逆风期大幅回调。"],
            "deep_analysis": {"core_method": "不应该在薄日模式中展开五维长段。"},
        }
    ]
    md, payload = render_report_v2(articles, date="2026-12-25")

    assert payload["thin_day"] is True
    assert "薄日提示" in md
    assert "**深度评价：**" not in md
    assert "今日无必读" in md
    assert payload["must_read_empty_reason"]
    assert "无硬数据" in md
    assert payload["metrics"]["summary_occurrences"] == 1
    assert pf.extract_stats(md)["worth_reading"] == 1
    assert RAW_HTML_TAG_RE.search(md) is None


def test_zero_articles_report_is_valid():
    """0 新增日仍产出合法最小报告，守 C-2/C-5/C-6/C-10."""
    md, payload = render_report_v2(
        [],
        date="2026-12-25",
        crawl_stats={
            "total_users": 17,
            "successful": 17,
            "failed": 0,
            "new_articles": 0,
        },
        accounts_info={"enabled_accounts": 17, "disabled_accounts": 2},
    )
    assert payload["thin_day"] is True
    assert payload["counts"]["total"] == 0
    assert "今日无新增文章" in md
    stats = pf.extract_stats(md)
    assert {
        k: stats[k] for k in ("must_read", "worth_reading", "market_news", "reference")
    } == {
        "must_read": 0,
        "worth_reading": 0,
        "market_news": 0,
        "reference": 0,
    }
    assert "*报告生成时间：" in md
    assert "*分析模型：" in md
    assert RAW_HTML_TAG_RE.search(md) is None


def test_dataclass_article_input_and_html_and_foreign_link_sanitization():
    """兼容 dataclass 对象输入；剥离原始 HTML 标签；净化正文中的其他雪球文章链接（C-4/C-10）."""

    @dataclass
    class FakeArticleV2:
        id: str
        uid: str
        article_id: str
        author: str
        title: str
        url: str
        priority: str
        score: int
        quality_passed: bool
        summary: str
        core_points: list[str]
        key_risks: str
        outlook: str
        category: str
        deep_analysis: dict[str, str]

    obj = FakeArticleV2(
        id="111_222",
        uid="111",
        article_id="222",
        author="测试作者",
        title="带<script>alert(1)</script>标签的标题",
        url="https://xueqiu.com/111/222",
        priority="must_read",
        score=70,
        quality_passed=True,
        summary="一句干净总结",
        core_points=["引用旧帖 https://xueqiu.com/999/888 论证观点 <br> 换行"],
        key_risks="风险包含<div>标签</div>但应保留 <60 数值比较",
        outlook="观察 >16K 变化",
        category="公司研究",
        deep_analysis={"business_quality": "护城河扎实"},
    )
    # 加 3 篇辅助过薄日阈值，测试完整渲染路径
    filler = [
        {
            "id": f"300_{i}",
            "uid": "300",
            "article_id": str(i),
            "author": f"作者{i}",
            "title": f"标题{i}",
            "url": f"https://xueqiu.com/300/{i}",
            "priority": "reference",
            "quality_passed": True,
            "summary": f"参考摘要{i}",
        }
        for i in range(1, 4)
    ]
    md, _ = render_report_v2([obj, *filler], date="2026-12-25")

    assert RAW_HTML_TAG_RE.search(md) is None
    assert "<60" in md
    assert ">16K" in md
    # C-4：正文里不能出现其他雪球文章的 https://xueqiu.com/999/888 链接
    assert "https://xueqiu.com/999/888" not in md
    assert "https://xueqiu.com/111/222" in md


def test_coverage_gap_banner_and_long_paragraph_split():
    """缺片声明（T1-6）与 >220 字长段纯排版拆分（LN-2）."""
    cov = build_coverage_info(
        crawl_stats={
            "total_users": 17,
            "successful": 15,
            "failed": 2,
            "failed_accounts": ["逸修1", "林文丰"],
            "blocked_articles": 3,
        },
        accounts_info={"enabled_accounts": 17, "disabled_accounts": 2},
        analysis_timed_out=1,
    )
    assert cov["has_gap"] is True
    assert "爬取失败账号 2 个" in cov["gap_summary"]
    assert "风控拦截 3 篇" in cov["gap_summary"]
    assert "分析超时 1 篇" in cov["gap_summary"]

    long_text = (
        "。".join(
            [
                f"这是第{i}句用于测试长段自动按句界拆分的完整中文句子内容"
                for i in range(1, 15)
            ]
        )
        + "。"
    )
    parts = split_long_paragraph(long_text, max_len=220)
    assert len(parts) >= 2
    assert all(len(p) <= 220 for p in parts)
    assert "".join(parts) == long_text


def test_demoted_reason_labels_cover_all_8_enums():
    expected = {
        "reprint",
        "pnl_showoff",
        "account_quota",
        "no_verifiable_data",
        "event_merged",
        "short_post",
        "analysis_timeout",
        "llm_failed",
    }
    assert expected.issubset(set(DEMOTED_REASON_LABELS.keys()))


# ── N-2 今日要点（top_points）补足契约测试 ────────────────────────────────


def _make_article(
    idx: int,
    *,
    priority: str,
    score: int,
    author: str = "",
    event_key: str = "",
    quality_passed: bool = True,
) -> dict:
    return {
        "id": f"{1000 + idx}_{2000 + idx}",
        "uid": str(1000 + idx),
        "article_id": str(2000 + idx),
        "author": author or f"作者{idx}",
        "title": f"{priority}深度观察第{idx}篇标题",
        "url": f"https://xueqiu.com/{1000 + idx}/{2000 + idx}",
        "publish_ts": "2026-12-25T07:00:00",
        "quality_passed": quality_passed,
        "stocks": [f"标的{idx}(0000{idx})"],
        "category": "公司研究",
        "topic_category": "科技/AI/互联网",
        "score": score,
        "priority": priority,
        "importance": 4,
        "event_key": event_key,
        "verifiable_facts": [
            {
                "fact": f"标的{idx}营收增长",
                "value": f"{10 + idx}",
                "unit": "%",
                "quote": f"营收增长{10 + idx}%",
            }
        ],
        "summary": f"第{idx}篇唯一摘要内容，用于验证全文仅在速览出现一次",
        "core_points": [f"第{idx}篇核心论点详述，包含完整因果链与数据支撑。"],
        "key_risks": f"第{idx}篇关键风险提示。",
        "outlook": f"第{idx}篇后续跟踪指标。",
        "deep_analysis": {"business_quality": f"第{idx}篇商业模式评价。"},
    }


def test_top_points_backfill_matrix_0_1_2_3_5_and_thin_day(tmp_path: Path):
    """N-2 契约：覆盖必读=0/1/2/3/5/6 与薄日场景，验证补足数量、去重、链接、DD-1 与 push_feishu 兼容."""
    cases = [
        # (mr_cnt, wr_cnt, ref_cnt, expected_len, expected_backfilled_cnt)
        (0, 4, 3, 3, 3),  # 必读=0：从值得关注补足 3 条，同时保留「今日无必读」原因
        (1, 4, 2, 3, 2),  # 必读=1：补 2 条值得关注 → 共 3 条
        (2, 4, 2, 3, 1),  # 必读=2：补 1 条值得关注 → 共 3 条
        (3, 4, 2, 3, 0),  # 必读=3：直接取必读，不补值得关注
        (5, 4, 2, 5, 0),  # 必读=5：直接取必读 5 条
        (6, 2, 1, 5, 0),  # 必读=6：上限截断为 5 条
        (0, 1, 4, 1, 1),  # 薄日（0+1<3）：有多少出多少，绝不从参考硬凑
        (1, 1, 4, 2, 1),  # 薄日（1+1<3）：共 2 条，绝不从参考硬凑
        (0, 0, 4, 0, 0),  # 仅参考：0 条，绝不从参考硬凑
    ]
    for mr_cnt, wr_cnt, ref_cnt, exp_len, exp_bf in cases:
        arts: list[dict] = []
        seq = 1
        for i in range(mr_cnt):
            arts.append(_make_article(seq, priority="must_read", score=90 - i))
            seq += 1
        for i in range(wr_cnt):
            arts.append(_make_article(seq, priority="worth_reading", score=59 - i))
            seq += 1
        for i in range(ref_cnt):
            arts.append(_make_article(seq, priority="reference", score=20 - i))
            seq += 1

        md, payload = render_report_v2(arts, date="2026-12-25")
        tp = payload["top_points"]
        assert len(tp) == exp_len, f"case {(mr_cnt, wr_cnt, ref_cnt)}: got {len(tp)}"
        assert sum(1 for x in tp if x["backfilled"]) == exp_bf
        # 绝不从参考硬凑，且 URL / ID 严格不重复
        assert all(x["priority"] in ("must_read", "worth_reading") for x in tp)
        assert len({x["url"] for x in tp}) == len(tp)
        assert len({(x["uid"], x["article_id"]) for x in tp}) == len(tp)

        # Markdown 今日要点段校验：2 空格缩进 + 带 [原文](url) + 无必读时保留原因
        top_sec = md.split("## 一、今日要点")[1].split("## 二、优先级分类")[0]
        ol_lines = [ln for ln in top_sec.splitlines() if re.match(r"^  \d+\.\s+", ln)]
        assert len(ol_lines) == exp_len
        assert all("[原文](https://xueqiu.com/" in ln for ln in ol_lines)
        if mr_cnt == 0:
            assert "今日无必读：" in top_sec

        # 守既有契约：DD-1 / DD-2 / DD-3 / C-4 / push_feishu
        m = payload["metrics"]
        if mr_cnt + wr_cnt > 0:
            assert m["summary_occurrences"] == 1
        assert m["head_risk_same_source_count"] == 0
        assert m["model_name_count"] == 1
        assert m["duplicate_char_ratio"] <= 0.03
        # push_feishu 提取的标题仅来自必读/值得关注，不被今日要点污染
        if mr_cnt + wr_cnt > 0:
            assert len(pf._extract_article_titles(md)) == mr_cnt + wr_cnt
        assert len(pf.extract_must_read(md)) == mr_cnt

        # parse_daily_report 选文集合不变（必读 + 值得关注，不含参考）
        case_dir = tmp_path / f"c_{mr_cnt}_{wr_cnt}_{ref_cnt}"
        case_dir.mkdir()
        (case_dir / "2026-12-25.md").write_text(md, encoding="utf-8")
        sel = pdr.extract_selected_articles("2026-12-25", report_dir=case_dir)
        assert len(sel) == mr_cnt + wr_cnt


def test_top_points_backfill_prefers_distinct_event_and_dedupes():
    """N-2 补足优先取非同事件附属篇，避免同事件占据多个要点位."""
    arts = [
        _make_article(1, priority="must_read", score=75),
        _make_article(2, priority="worth_reading", score=58, event_key="NVDA/capex"),
        _make_article(3, priority="worth_reading", score=56, event_key="NVDA/capex"),
        _make_article(4, priority="worth_reading", score=50, event_key=""),
    ]
    _, payload = render_report_v2(arts, date="2026-12-25")
    tp = payload["top_points"]
    assert len(tp) == 3
    # 应选 #1 (必读)、#2 (事件主篇)、#4 (独立事件)，而非把 #3 (同事件附属篇) 放进来
    assert [x["article_id"] for x in tp] == ["2001", "2002", "2004"]
