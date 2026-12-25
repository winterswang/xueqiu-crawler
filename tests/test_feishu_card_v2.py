"""T3-2 飞书卡 V2 + 热点修复 + wrapper 单测与回放验证。"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import scripts.feishu_card_v2 as fc
import scripts.push_feishu as pf


SAMPLE_V2_MD = """# 📊 价值投资日报 · 2026-12-25（周五）

> **覆盖声明**：启用账号 17/17 有结果（成功 8 / 无更新 7 / 重复 2 / 失败 0）· 新增 13 篇 · 数据截至 08:17

## 二、优先级分类

| 优先级 | 数量 | 说明 |
|---|---|---|
| 🔴 必读 | 2 | 高质量长文 |
| 🟡 值得关注 | 2 | 有价值观点 |
| 📰 市场资讯 | 0 | 资讯 |
| 🔵 参考 | 5 | 短帖 |

## 三、📌 今日核心观点速览

### 🔴 核心观点

- **海豚研究君**「SpaceX(SPCX)」：2500 亿采购算力豪赌 [原文](https://xueqiu.com/6249637706/422186884)

### ⚠️ 风险与机会

- → 见各篇「关键风险」。

## 四、文章详情

### 🔴 必读

#### 1. 2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？

- **作者**：海豚研究君 · **发布**：12-24 15:50 · **链接**：https://xueqiu.com/6249637706/422186884

#### 2. 港股高股息印钞机中国宏桥 VS 中海油

- **作者**：吉吉Queen · **发布**：12-24 14:20 · **链接**：https://xueqiu.com/3452146899/422182784

### 🟡 值得关注

#### 1. 量子科技行业深度梳理

- **作者**：慧博

#### 2. 美国芯片出口管制法案动的是哪一环

- **作者**：慧博

*报告生成时间：2026-12-25 08:17:45*
*分析模型：deepseek-v4-1-flash-260910*
"""


def _mock_llm(
    monkeypatch,
    *,
    content: str | None = "",
    reasoning: str | None = None,
    finish_reason: str = "stop",
    raises: bool = False,
):
    calls: list[dict] = []

    class _Usage:
        prompt_tokens = 120
        completion_tokens = 85
        total_tokens = 205

    class _Msg:
        def __init__(self):
            self.content = content
            self.reasoning_content = reasoning

    class _Choice:
        def __init__(self):
            self.message = _Msg()
            self.finish_reason = finish_reason

    class _Resp:
        def __init__(self):
            self.choices = [_Choice()]
            self.usage = _Usage()

    class _Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if raises:
                raise RuntimeError("llm down")
            return _Resp()

    class _Client:
        def __init__(self):
            self.chat = type("C", (), {"completions": _Completions()})()

    monkeypatch.setattr(pf, "_client", _Client())
    return calls


# ── Card V2 双载荷结构与约束 ─────────────────────────────────────────────


def test_card_v2_default_t03_conservative_and_no_feedback():
    doc = fc.build_card_document(
        date="2026-12-25",
        hot_topics="英伟达获 SpaceX 2500 亿算力大单，港股高股息聚焦宏桥与中海油。",
        hot_mode="llm",
        must_read_items=[
            {
                "title": "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？",
                "author": "海豚研究君",
                "summary": "短期双赢但长尾风险自担",
            }
        ],
        stats={
            "must_read": 1,
            "worth_reading": 4,
            "market_news": 0,
            "reference": 7,
            "coverage": "17/17",
            "data_cutoff": "08:17",
            "has_gap": False,
        },
        ima_note_url="https://ima.qq.com/note/7542020734208483",
        local_html_path="/Users/test/data/daily_reports/2026-12-25.html",
        html_button_enabled=False,
    )

    assert fc.validate_card_document(doc) == []
    assert doc["schema_version"] == "2.0"
    assert doc["card_payload"]["schema"] == "2.0"
    assert "schema" not in doc["card_payload_v1"]
    assert doc["links"]["html_button_enabled"] is False
    # 底部正文包含本机路径，且无 file:// 按钮、无 callback 按钮
    serialized = json.dumps(doc["card_payload"], ensure_ascii=False)
    assert "file://" not in serialized
    assert "callback" not in serialized
    assert "/Users/test/data/daily_reports/2026-12-25.html" in serialized
    assert fc.collect_card_text_length(doc["card_payload"]) <= fc.MAX_CARD_TEXT_CHARS


def test_card_v2_with_html_button_enabled():
    doc = fc.build_card_document(
        date="2026-12-25",
        hot_topics="热点摘要测试内容，至少十个字符。",
        hot_mode="llm",
        must_read_items=[],
        stats={
            "must_read": 0,
            "worth_reading": 2,
            "reference": 3,
            "coverage": "17/17",
            "data_cutoff": "08:15",
            "has_gap": True,
            "gap_detail": "账号 X 超时",
        },
        ima_note_url="https://ima.qq.com/note/123",
        local_html_path="/tmp/2026-12-25.html",
        html_button_enabled=True,
        no_must_read_reason="当日文章均未满足可核数据门槛",
        color="orange",
    )

    assert fc.validate_card_document(doc) == []
    serialized = json.dumps(doc["card_payload"], ensure_ascii=False)
    assert "file:///tmp/2026-12-25.html" in serialized
    assert "今日无必读文章（当日文章均未满足可核数据门槛）" in serialized
    assert "有缺片" in serialized


def test_card_v2_enforces_3500_char_limit_even_with_huge_inputs():
    doc = fc.build_card_document(
        date="2026-12-25",
        hot_topics="超长热点" * 1500,
        hot_mode="llm",
        must_read_items=[
            {"title": "标题" * 200, "author": "作者", "summary": "摘要" * 200}
            for _ in range(5)
        ],
        stats={"must_read": 5, "worth_reading": 10, "reference": 20},
        ima_note_url="https://ima.qq.com/note/abc",
        html_button_enabled=False,
    )

    assert fc.validate_card_document(doc) == []
    assert len(doc["summary_text"]) <= fc.MAX_CARD_TEXT_CHARS
    assert fc.collect_card_text_length(doc["card_payload"]) <= fc.MAX_CARD_TEXT_CHARS
    assert fc.collect_card_text_length(doc["card_payload_v1"]) <= fc.MAX_CARD_TEXT_CHARS


# ── 热点摘要 4 场景（正常 / reasoning 回退 / refusal / 异常）+ 诊断日志 ───


def test_hot_topics_4_scenarios_and_debug_log(monkeypatch, tmp_path: Path):
    debug_log = tmp_path / "debug.log"

    # 1. 正常 content + 核验 max_tokens=1024, timeout=45
    calls = _mock_llm(
        monkeypatch,
        content="英伟达获 SpaceX 2500 亿算力订单；宏桥与中海油高股息逻辑对比鲜明。",
    )
    text, mode = pf.generate_hot_topics_summary_with_meta(
        SAMPLE_V2_MD, debug_log=debug_log
    )
    assert mode == "llm"
    assert "SpaceX" in text
    assert calls[0]["max_tokens"] == 1024
    assert calls[0]["timeout"] == 45

    # 2. content 为空 + reasoning_content 末段回退
    _mock_llm(
        monkeypatch,
        content="",
        reasoning=(
            "让我先分析一下这四篇文章的核心主题。\n\n"
            "英伟达斩获 SpaceX 算力大单，半导体设备运维管制收紧，宏桥与海油股息路径分化。"
        ),
        finish_reason="length",
    )
    text2, mode2 = pf.generate_hot_topics_summary_with_meta(
        SAMPLE_V2_MD, debug_log=debug_log
    )
    assert mode2 == "llm"
    assert "英伟达斩获 SpaceX" in text2

    # 3. refusal 推脱串 → 走 V2 结构化标题兜底
    _mock_llm(monkeypatch, content="抱歉，未收到文章标题，请重新提供。")
    text3, mode3 = pf.generate_hot_topics_summary_with_meta(
        SAMPLE_V2_MD, debug_log=debug_log
    )
    assert mode3 == "fallback"
    assert text3.startswith("🔴 必读：")
    assert "🟡 值得关注：" in text3
    assert len(text3) <= 120

    # 4. LLM 异常 → 走 V2 结构化标题兜底
    _mock_llm(monkeypatch, raises=True)
    text4, mode4 = pf.generate_hot_topics_summary_with_meta(
        SAMPLE_V2_MD, debug_log=debug_log
    )
    assert mode4 == "fallback"
    assert "🔴 必读：" in text4

    # 主题分类小标（如 `#### 🚀 科技/AI/互联网（3篇）`）不得混入兜底标题
    md_with_topic = (
        "### 🟡 值得关注\n\n#### 🚀 科技/AI/互联网（3篇）\n\n"
        "#### 1. 量子科技行业深度\n\n#### 2. 美国芯片出口管制\n"
    )
    fb_topic = pf._fallback_topics(md_with_topic)
    assert "🚀" not in fb_topic
    assert "量子科技行业深度" in fb_topic

    # 诊断日志 4 行均为合法 JSON，含 finish_reason / content_len / reasoning_len / usage / hot_mode
    rows = [
        json.loads(line)
        for line in debug_log.read_text(encoding="utf-8").strip().splitlines()
    ]
    assert len(rows) == 4
    assert [r["hot_mode"] for r in rows] == ["llm", "llm", "fallback", "fallback"]
    assert rows[1]["reasoning_len"] > 0
    assert rows[1]["source"] == "reasoning_content"
    assert rows[3]["error"] == "llm down"


# ── push_feishu CLI：sidecar 优先 + card.json 落盘 + run_meta 隔离 ─────────


def test_push_feishu_cli_prefers_sidecar_and_isolates_shadow_run_meta(
    monkeypatch, tmp_path: Path, capsys
):
    report_dir = tmp_path / "daily_reports_v2"
    report_dir.mkdir()
    (report_dir / "2026-12-25.md").write_text(SAMPLE_V2_MD, encoding="utf-8")
    (report_dir / "2026-12-25.html").write_text("<html></html>", encoding="utf-8")
    sidecar = {
        "date": "2026-12-25",
        "counts": {
            "must_read": 1,
            "worth_reading": 3,
            "market_news": 0,
            "reference": 4,
        },
        "coverage": {
            "enabled_accounts": 17,
            "successful": 17,
            "failed": 0,
            "data_cutoff": "08:14",
        },
        "selected": [
            {
                "priority": "must_read",
                "title": "真标题来自 sidecar",
                "author": "海豚研究君",
                "summary": "sidecar 一句话摘要",
            }
        ],
    }
    (report_dir / "2026-12-25.json").write_text(
        json.dumps(sidecar, ensure_ascii=False), encoding="utf-8"
    )

    prod_meta = tmp_path / "prod_run_meta.json"
    prod_meta.write_text(json.dumps({"report_version": "v1"}), encoding="utf-8")
    monkeypatch.setattr(pf, "RUN_META_PATH", prod_meta)
    monkeypatch.setenv("IMA_NOTE_URL", "https://ima.qq.com/note/7542020734208483")
    _mock_llm(monkeypatch, content="热点总结一句话，覆盖算力与高股息主线。")

    card_out = report_dir / "2026-12-25.card.json"
    rc = pf.main(
        [
            "--date",
            "2026-12-25",
            "--report-dir",
            str(report_dir),
            "--card-json",
            str(card_out),
            "--debug-log",
            str(tmp_path / "dbg.log"),
        ]
    )
    assert rc == 0
    assert card_out.exists()

    card_doc = json.loads(card_out.read_text(encoding="utf-8"))
    assert fc.validate_card_document(card_doc) == []
    assert card_doc["stats"]["must_read"] == 1
    assert card_doc["stats"]["coverage"] == "17/17"
    assert "真标题来自 sidecar" in card_doc["summary_text"]
    assert card_doc["hot_mode"] == "llm"

    # 关键隔离校验：非默认 report_dir 未显式传 --run-meta 时，绝不碰生产 run_meta
    assert json.loads(prod_meta.read_text(encoding="utf-8")) == {"report_version": "v1"}

    # 显式传 --run-meta 时原子合并保留原字段
    explicit_meta = tmp_path / "shadow_meta.json"
    explicit_meta.write_text(
        json.dumps({"report_version": "v2", "tokens_total": 51200}), encoding="utf-8"
    )
    rc2 = pf.main(
        [
            "--date",
            "2026-12-25",
            "--report-dir",
            str(report_dir),
            "--card-json",
            str(card_out),
            "--run-meta",
            str(explicit_meta),
            "--debug-log",
            str(tmp_path / "dbg.log"),
        ]
    )
    assert rc2 == 0
    merged = json.loads(explicit_meta.read_text(encoding="utf-8"))
    assert merged["report_version"] == "v2"
    assert merged["tokens_total"] == 51200
    assert merged["hot_mode"] == "llm"
    assert merged["card_json_path"] == str(card_out)


# ── Wrapper 演练（SKIP_SEND=1，不发真实消息） ────────────────────────────


def test_wrapper_simulate_v2_and_legacy_fallback(tmp_path: Path):
    wrapper = Path.home() / ".hermes/scripts/xueqiu_crawler_daily_cron.sh"
    if not wrapper.exists():
        pytest.skip("wrapper script not found")

    summary_file = tmp_path / "summary.txt"
    summary_file.write_text(
        "📊 价值投资日报 - 2026-12-25\n📰 今日热点\n测试热点\n📄 查看完整日报：https://ima.qq.com/note/1\n",
        encoding="utf-8",
    )
    card_json = tmp_path / "2026-12-25.card.json"
    doc = fc.build_card_document(
        date="2026-12-25",
        hot_topics="热点测试内容用于 wrapper 演练。",
        hot_mode="llm",
        must_read_items=[],
        stats={"must_read": 0, "worth_reading": 2, "reference": 3},
        ima_note_url="https://ima.qq.com/note/1",
    )
    card_json.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")

    # 1. V2 card.json 路径
    env_v2 = os.environ.copy()
    env_v2.update(
        {
            "SIMULATE_SUMMARY_FILE": str(summary_file),
            "SIMULATE_RC": "0",
            "SIMULATE_DATE": "2026-12-25",
            "SIMULATE_CARD_JSON": str(card_json),
            "CARD_V2_ENABLED": "1",
            "SKIP_SEND": "1",
        }
    )
    r_v2 = subprocess.run(
        ["bash", str(wrapper)], capture_output=True, text=True, env=env_v2, timeout=30
    )
    assert r_v2.returncode == 0, r_v2.stderr
    assert "[simulate] card_v2" in r_v2.stderr
    assert r_v2.stdout == ""

    # 2. CARD_V2_ENABLED=0 回退旧正则路径
    env_legacy = os.environ.copy()
    env_legacy.update(
        {
            "SIMULATE_SUMMARY_FILE": str(summary_file),
            "SIMULATE_RC": "0",
            "SIMULATE_DATE": "2026-12-25",
            "CARD_V2_ENABLED": "0",
            "SKIP_SEND": "1",
        }
    )
    r_old = subprocess.run(
        ["bash", str(wrapper)],
        capture_output=True,
        text=True,
        env=env_legacy,
        timeout=30,
    )
    assert r_old.returncode == 0, r_old.stderr
    assert "[simulate] card title=📊 价值投资日报 - 2026-12-25" in r_old.stderr
    assert r_old.stdout == ""
