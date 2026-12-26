"""V2.1 D 跨日主线轻量版（crossday.py）+ C 指标口径（meta_line_ratio）单元测试.

覆盖：
- D 零 LLM：crossday 模块不 import 任何 analyzer / llm 模块；
- event_key 优先 → 主标的（stocks[0]）回退；
- 近 7 日窗口（8 日外不匹配）、按日计数、最近日期优先；
- 无历史 → None（渲染层 0 标记、不报错）；
- 渲染「续」行仅出现在详写（非薄日）必读/值得关注文章，参考不渲染；
- `continuation_marked_count` 观察指标；
- `crossday.enabled: false` 1 行回退（不加载历史、零标记）。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import generate_report_v2 as gr2  # noqa: E402
from report_v2 import crossday  # noqa: E402
from report_v2.render_md import render_report_v2  # noqa: E402
from report_v2.schema import load_report_v2_config  # noqa: E402


def _write_history(report_dir: Path, date: str, articles: list[dict]) -> None:
    """写入一份 `{date}.json` 历史 sidecar（含 articles 数组）。"""
    report_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": date,
        "report_version": "v2",
        "articles": articles,
    }
    (report_dir / f"{date}.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )


def _hist_article(
    *,
    priority: str = "must_read",
    event_key: str = "",
    stock: str = "",
    summary: str = "历史结论",
    url: str = "https://xueqiu.com/1/1",
) -> dict:
    return {
        "priority": priority,
        "event_key": event_key,
        "stocks": [stock] if stock else [],
        "summary": summary,
        "url": url,
    }


# ── crossday 纯逻辑 ──────────────────────────────────────────────────────


def test_load_history_event_key_priority(tmp_path: Path):
    """同 event_key 优先命中；即便主标的与当日不同也按 event_key 匹配。"""
    report_dir = tmp_path / "daily_reports"
    _write_history(
        report_dir,
        "2026-12-25",
        [_hist_article(event_key="OIL/hormuz_disruption", stock="中国海洋石油(00883)",
                       summary="油价复盘结论", url="https://xueqiu.com/9/9")],
    )
    hist = crossday.load_history(report_dir, "2026-12-26", days=7)
    assert hist is not None
    cont = hist.find("OIL/hormuz_disruption", ["别的标的(00001)"])
    assert cont == {
        "prev_date": "2026-12-25",
        "prev_count_7d": 1,
        "prev_summary": "油价复盘结论",
        "prev_url": "https://xueqiu.com/9/9",
        "match_by": "event_key",
    }


def test_load_history_stock_fallback(tmp_path: Path):
    """无 event_key 时按主标的 stocks[0] 归一化回退匹配（剥离括号内代码）。"""
    report_dir = tmp_path / "daily_reports"
    _write_history(
        report_dir,
        "2026-12-25",
        [_hist_article(event_key="", stock="中信证券(600030.SH)", summary="券商口径",
                       url="https://xueqiu.com/2/2")],
    )
    hist = crossday.load_history(report_dir, "2026-12-26", days=7)
    assert hist is not None
    # 归一化：括号内代码不同也命中
    cont = hist.find("", ["中信证券(600030)"])
    assert cont is not None
    assert cont["match_by"] == "stock"
    assert cont["prev_date"] == "2026-12-25"
    assert cont["prev_count_7d"] == 1


def test_load_history_no_match_and_out_of_window(tmp_path: Path):
    """无匹配返回 None；8 日外历史不在近 7 日窗口内，也不参与匹配。"""
    report_dir = tmp_path / "daily_reports"
    # 8 日前的历史（窗口外）
    _write_history(
        report_dir,
        "2026-12-18",
        [_hist_article(event_key="OLD/out_of_window", stock="老标的(00001)",
                       summary="过期结论")],
    )
    hist = crossday.load_history(report_dir, "2026-12-26", days=7)
    # 窗口内无任何可读历史 → 返回 None
    assert hist is None


def test_load_history_empty_returns_none(tmp_path: Path):
    """近 7 日无任何 {date}.json 历史时返回 None（渲染层 0 标记不报错）。"""
    report_dir = tmp_path / "daily_reports"
    report_dir.mkdir(parents=True)
    hist = crossday.load_history(report_dir, "2026-12-26", days=7)
    assert hist is None


def test_load_history_counts_distinct_days_and_latest_date(tmp_path: Path):
    """同 event_key 出现在 3 个不同日期：prev_count_7d=3、prev_date=最近一日。"""
    report_dir = tmp_path / "daily_reports"
    for d, s in [("2026-12-23", "第1天"), ("2026-12-24", "第2天"), ("2026-12-25", "第3天")]:
        _write_history(
            report_dir, d,
            [_hist_article(event_key="STK/consolidation", stock="腾讯控股(00700.HK)",
                           summary=s, url=f"https://xueqiu.com/3/{d[-2:]}")],
        )
    hist = crossday.load_history(report_dir, "2026-12-26", days=7)
    assert hist is not None
    cont = hist.find("STK/consolidation", [])
    assert cont["prev_date"] == "2026-12-25"
    assert cont["prev_count_7d"] == 3
    assert cont["prev_summary"] == "第3天"


def test_crossday_module_has_no_llm_import():
    """D 零 LLM：crossday 模块不得 import analyzer / llm / openai 等 LLM 依赖。"""
    src = (PROJECT_ROOT / "scripts" / "report_v2" / "crossday.py").read_text(
        encoding="utf-8"
    )
    import_lines = [
        ln.strip() for ln in src.splitlines()
        if ln.strip().startswith(("import ", "from "))
    ]
    assert import_lines, "crossday 应有标准库 import"
    for ln in import_lines:
        for forbidden in ("analyzer", "llm", "openai", "requests", "httpx", "aiohttp"):
            assert forbidden not in ln, f"crossday 不应 import LLM/网络依赖: {ln!r}"


# ── 渲染「续」行与观察指标 ──────────────────────────────────────────────


def _mk_article(
    *,
    id_: str,
    author: str,
    priority: str,
    stocks: list[str],
    event_key: str = "",
    summary: str = "某结论",
    continuation: dict | None = None,
) -> dict:
    return {
        "id": id_,
        "uid": "100",
        "article_id": id_,
        "author": author,
        "title": f"标题{id_}",
        "url": f"https://xueqiu.com/100/{id_}",
        "publish_ts": "2026-12-26T08:00:00",
        "publish_time_raw": "08:00",
        "content_chars": 5000,
        "truncated": False,
        "truncated_limit": 16000,
        "content_source": "full",
        "quality_passed": True,
        "issues": [],
        "stocks": stocks,
        "markets": [],
        "category": "公司研究",
        "topic_category": "其他",
        "score": 70,
        "scores": {"total": 70},
        "priority": priority,
        "demoted_reason": None,
        "demoted_reasons": [],
        "importance": 4,
        "event_key": event_key,
        "is_reprint": False,
        "verifiable_facts": [{"fact": "营收", "value": "100", "unit": "亿", "quote": "营收 100 亿"}],
        "summary": summary,
        "core_points": ["核心观点一条。"],
        "key_risks": "竞争加剧。",
        "outlook": "跟踪下季利润率。",
        "deep_analysis": {"business_quality": "护城河稳固。"},
        "tokens_in": 0,
        "tokens_out": 0,
        "latency_ms": 0,
        "mock": False,
        "reference_summary": "",
        "merged_into": None,
        "continuation": continuation,
    }


def test_render_continuation_line_full_article_only(tmp_path: Path):
    """「续」行仅渲染在详写（非薄日）必读/值得关注文章；参考不渲染；计数正确。"""
    cont = {
        "prev_date": "2026-12-25",
        "prev_count_7d": 2,
        "prev_summary": "上次的完整结论摘要会被截断到四十字以内再多就省略",
        "prev_url": "https://xueqiu.com/9/9",
        "match_by": "event_key",
    }
    articles = [
        _mk_article(id_="1", author="大V甲", priority="must_read",
                    stocks=["腾讯控股(00700.HK)"], event_key="TENCENT/alpha",
                    continuation=cont),
        _mk_article(id_="2", author="大V乙", priority="worth_reading",
                    stocks=["贵州茅台(600519.SH)"], continuation=cont),
        _mk_article(id_="3", author="大V丙", priority="worth_reading",
                    stocks=["宁德时代(300750.SZ)"]),
        _mk_article(id_="4", author="大V丁", priority="worth_reading",
                    stocks=["比亚迪(002594.SZ)"]),
        _mk_article(id_="5", author="大V戊", priority="reference",
                    stocks=["美的集团(000333.SZ)"], continuation=cont),
    ]
    md, payload = render_report_v2(
        articles,
        date="2026-12-26",
        model_name="deepseek-v4-1-flash-260910",
        generated_at=datetime(2026, 12, 26, 8, 11, 0),
    )
    # 必读 1 + 值得关注（带 continuation）1 = 2 条「续」；参考段不渲染
    assert md.count("- **续**：") == 2
    assert "上次 2026-12-25（近 7 日第 2 次）" in md
    assert "上次结论：" in md
    assert "[上次原文](https://xueqiu.com/9/9)" in md
    # 「续」行紧跟「相关股票」行
    cont_line = [ln for ln in md.splitlines() if ln.startswith("- **续**：")][0]
    idx = md.splitlines().index(cont_line)
    assert md.splitlines()[idx - 1].startswith("- **相关股票**")
    # 参考段（### 🔵 参考 之后）不出现「续」
    ref_sec = md.split("### 🔵 参考")[1]
    assert "- **续**：" not in ref_sec
    # 观察指标：必读 1 + 值得关注主篇 1 = 2
    assert payload["metrics"]["continuation_marked_count"] == 2


def test_render_no_continuation_when_prev_count_zero(tmp_path: Path):
    """prev_count_7d == 0 或缺失 continuation 时不渲染「续」行、计数为 0。"""
    articles = [
        _mk_article(id_="1", author="大V甲", priority="must_read",
                    stocks=["腾讯控股(00700.HK)"],
                    continuation={"prev_date": "2026-12-25", "prev_count_7d": 0,
                                  "prev_summary": "", "prev_url": ""}),
        _mk_article(id_="2", author="大V乙", priority="worth_reading",
                    stocks=["贵州茅台(600519.SH)"]),
        _mk_article(id_="3", author="大V丙", priority="worth_reading",
                    stocks=["宁德时代(300750.SZ)"]),
        _mk_article(id_="4", author="大V丁", priority="worth_reading",
                    stocks=["比亚迪(002594.SZ)"]),
    ]
    md, payload = render_report_v2(
        articles,
        date="2026-12-26",
        model_name="deepseek-v4-1-flash-260910",
        generated_at=datetime(2026, 12, 26, 8, 11, 0),
    )
    assert "- **续**：" not in md
    assert payload["metrics"]["continuation_marked_count"] == 0


def _build_data_dir(tmp_path: Path, count: int = 4) -> Path:
    """搭一个含 count 篇文章的可分析数据目录（返回 data_dir）。"""
    data_dir = tmp_path / "data"
    (data_dir / "daily_reports").mkdir(parents=True)
    index_articles: dict[str, dict] = {}
    for i in range(1, count + 1):
        uid = str(100000 + i)
        aid = str(900000 + i)
        user_dir = data_dir / uid
        user_dir.mkdir(parents=True, exist_ok=True)
        md_file = user_dir / f"{aid}.md"
        md_file.write_text(
            f"# 真标题第{i}篇\n\n> 作者：大V{i} | 发布时间：昨天 15:30\n\n"
            + "正文内容足够长，营收增长 25%，现金流 100 亿。" * 30,
            encoding="utf-8",
        )
        index_articles[f"{uid}_{aid}"] = {
            "article_id": aid,
            "user_id": uid,
            "title": f"列表截断旧标题第{i}篇...",
            "author": f"大V{i}",
            "publish_time": "昨天 15:30",
            "crawl_time": "2026-12-26T08:05:00",
            "filepath": str(md_file),
        }
    (data_dir / "index.json").write_text(
        json.dumps({"articles": index_articles}, ensure_ascii=False),
        encoding="utf-8",
    )
    return data_dir


class _FakeAnalyzer:
    """首篇命中 event_key=TENCENT/alpha + 主标的腾讯；其余为空 event_key 的合法文章。"""

    model_name = "deepseek-v4-1-flash-260910"

    def analyze_article(self, article: dict) -> dict:
        is_first = article.get("article_id") == "900001"
        event_key = "TENCENT/alpha" if is_first else ""
        stock = "腾讯控股(00700.HK)" if is_first else "其他标的(00001)"
        return {
            "quality_passed": True,
            "issues": [],
            "priority": "must_read" if is_first else "worth_reading",
            "scores": {"total": 72 if is_first else 48},
            "demoted": None,
            "analysis": {
                "summary": "今日核心结论",
                "category": "公司研究",
                "topic_category": "其他",
                "related_stocks": [stock],
                "importance": 4,
                "event_key": event_key,
                "verifiable_facts": [
                    {"fact": "营收", "value": "100", "unit": "亿", "quote": "营收 100 亿"}
                ],
                "core_points": ["核心观点一条。"],
                "deep_analysis": {"business_quality": "护城河稳固。"},
            },
        }

    def get_stats(self) -> dict:
        return {"total_calls": 4, "input_tokens": 400, "output_tokens": 200}


def test_generate_report_v2_marks_continuation_when_enabled(tmp_path: Path):
    """crossday 默认开启：同 event_key 的前日历史 → 详写文章渲染「续」行、计数 ≥1。"""
    data_dir = _build_data_dir(tmp_path, count=4)
    report_dir = data_dir / "daily_reports_v2"
    _write_history(
        report_dir,
        "2026-12-25",
        [_hist_article(event_key="TENCENT/alpha", stock="腾讯控股(00700.HK)",
                       summary="昨日腾讯结论", url="https://xueqiu.com/9/9")],
    )

    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date="2026-12-26",
        shadow=True,
        deadline_time="off",
        enable_html=False,
        analyzer=_FakeAnalyzer(),
    )
    assert "- **续**：" in res["report_md"]
    assert "上次 2026-12-25（近 7 日第 1 次）" in res["report_md"]
    assert "昨日腾讯结论" in res["report_md"]
    assert res["report_json"]["metrics"]["continuation_marked_count"] == 1
    # 零 LLM：crossday 不打 LLM，llm_calls 只来自 analyzer 本身（4 次）
    assert res["report_json"]["metrics"]["llm_calls"] == 4


def test_crossday_disabled_falls_back_to_v2(tmp_path: Path):
    """crossday.enabled=false：不加载历史、不打「续」标记（1 行回退 V2.0 行为）。"""
    cfg_file = tmp_path / "report_v2.yaml"
    cfg_file.write_text(
        "crossday:\n  enabled: false\n  history_days: 7\n", encoding="utf-8"
    )
    cfg = load_report_v2_config(cfg_file)
    assert cfg["crossday"]["enabled"] is False

    data_dir = _build_data_dir(tmp_path, count=4)
    report_dir = data_dir / "daily_reports_v2"
    _write_history(
        report_dir,
        "2026-12-25",
        [_hist_article(event_key="TENCENT/alpha", stock="腾讯控股(00700.HK)",
                       summary="昨日腾讯结论")],
    )

    orig_load = gr2.load_report_v2_config
    gr2.load_report_v2_config = lambda: {
        "crossday": {"enabled": False, "history_days": 7},
        "selection": {}, "dedupe": {}, "version": "v2",
    }
    try:
        res = gr2.generate_today_report_v2(
            data_dir=data_dir,
            date="2026-12-26",
            shadow=True,
            deadline_time="off",
            enable_html=False,
            analyzer=_FakeAnalyzer(),
        )
    finally:
        gr2.load_report_v2_config = orig_load

    assert "- **续**：" not in res["report_md"]
    assert res["report_json"]["metrics"].get("continuation_marked_count", 0) == 0
