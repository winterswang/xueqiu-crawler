"""T4-3 `check_daily_health.py --quality` 4 检 + quality_log.jsonl 单测与回归验证。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_daily_health as H  # noqa: E402


GOOD_V2_MD = """# 📊 价值投资日报 · 2026-12-25（周五）

> **覆盖声明**：启用账号 17/17 有结果（成功 8 / 无更新 7 / 重复 2 / 失败 0）· 数据截至 08:15

## 二、优先级分类

| 优先级 | 数量 | 说明 |
|---|---|---|
| 🔴 必读 | 2 | 高质量长文 |
| 🟡 值得关注 | 2 | 有价值观点 |
| 📰 市场资讯 | 0 | 资讯 |
| 🔵 参考 | 3 | 短帖 |

## 四、文章详情

### 🔴 必读

#### 1. SpaceX 2500 亿扫货英伟达的算力豪赌

- **作者**：海豚研究君 · **发布**：12-24 15:50 · **链接**：https://xueqiu.com/6249637706/422186884

#### 2. 港股高股息印钞机中国宏桥对比中海油

- **作者**：吉吉Queen · **发布**：12-24 14:20 · **链接**：https://xueqiu.com/3452146899/422182784

### 🟡 值得关注

#### 1. 量子科技行业深度梳理

- **作者**：慧博
- **降级**：转载/汇编类，封顶「值得关注」

#### 2. 某篇无硬数据长文

- **作者**：逸修1
- **降级**：无硬数据；同账号限额

## 附录：数据质量与生成信息

- 覆盖：17/17；缺片：无
- 分析统计：调用 12 次 · token 51,200

*报告生成时间：2026-12-25 08:15:30*
*分析模型：deepseek-v4-1-flash-260910*
"""


def _set_mtime(path: Path, dt: datetime) -> None:
    ts = dt.timestamp()
    os.utime(path, (ts, ts))


def test_quality_all_green_and_appends_log(tmp_path: Path):
    report_dir = tmp_path / "daily_reports"
    report_dir.mkdir()
    md_path = report_dir / "2026-12-25.md"
    md_path.write_text(GOOD_V2_MD, encoding="utf-8")
    _set_mtime(md_path, datetime(2026, 12, 25, 8, 15, 30))

    qlog = tmp_path / "quality_log.jsonl"
    res = H.run_quality_checks(
        "2026-12-25",
        report_dir=report_dir,
        quality_log_path=qlog,
        write_log=True,
    )
    assert res["ok"] is True
    assert all(c["ok"] for c in res["checks"])
    assert res["metrics"]["title_truncated_ratio"] == 0.0
    assert res["metrics"]["summary_lines"] == 0
    assert res["metrics"]["analysis_header_lines"] == 0
    assert res["metrics"]["model_name_count"] == 1
    assert res["metrics"]["invalid_demotions"] == []

    # 确认追加写入了一行合法 JSON
    lines = qlog.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    logged = json.loads(lines[0])
    assert logged["date"] == "2026-12-25"
    assert logged["ok"] is True


def test_q1_sla_boundary_production_vs_shadow(monkeypatch, tmp_path: Path):
    prod_dir = tmp_path / "daily_reports"
    prod_dir.mkdir()
    monkeypatch.setattr(H, "DAILY", prod_dir)

    md_path = prod_dir / "2026-12-25.md"
    md_path.write_text(GOOD_V2_MD, encoding="utf-8")

    # 08:20:59 通过
    _set_mtime(md_path, datetime(2026, 12, 25, 8, 20, 59))
    ok1, _, _ = H.check_quality_sla("2026-12-25", md_path, is_shadow_dir=False)
    assert ok1 is True

    # 08:21:00 超 SLA
    _set_mtime(md_path, datetime(2026, 12, 25, 8, 21, 0))
    ok2, detail2, _ = H.check_quality_sla("2026-12-25", md_path, is_shadow_dir=False)
    assert ok2 is False
    assert "08:20" in detail2

    # 影子目录 22:00 离线回放豁免墙钟
    shadow_dir = tmp_path / "daily_reports_v2"
    shadow_dir.mkdir()
    smd = shadow_dir / "2026-12-25.md"
    smd.write_text(GOOD_V2_MD, encoding="utf-8")
    _set_mtime(smd, datetime(2026, 12, 25, 22, 5, 0))
    ok3, _, m3 = H.check_quality_sla("2026-12-25", smd, is_shadow_dir=True)
    assert ok3 is True
    assert m3.get("shadow") is True


def test_q2_coverage_and_gap_declaration():
    # 有 failed=1 且首部无「缺片」→ 失败
    ok_bad, detail_bad, _ = H.check_quality_coverage(
        "2026-12-25",
        GOOD_V2_MD,
        sidecar={"coverage": {"failed": 1, "blocked_articles": 0}},
    )
    assert ok_bad is False
    assert "缺片" in detail_bad

    # 首部加入「缺片」行 → 通过
    md_with_gap = GOOD_V2_MD.replace(
        "> **覆盖声明**",
        "> **覆盖声明**：16/17\n> ⚠️ **缺片声明**：账号 A 超时\n> **原覆盖声明**",
    )
    ok_good, _, _ = H.check_quality_coverage(
        "2026-12-25",
        md_with_gap,
        sidecar={"coverage": {"failed": 1, "blocked_articles": 0}},
    )
    assert ok_good is True


def test_q3_readability_thresholds():
    # 10 篇中 1 篇截断（10%）通过；2 篇截断（20%）失败
    titles_10 = "\n".join(f"#### {i}. 正常完整标题第{i}篇" for i in range(1, 10))
    md_10pct = (
        titles_10 + "\n#### 10. 截断标题…\n*分析模型：deepseek-v4-1-flash-260910*\n"
    )
    ok_10, _, _ = H.check_quality_readability(md_10pct)
    assert ok_10 is True

    md_20pct = (
        "\n".join(f"#### {i}. 正常完整标题第{i}篇" for i in range(1, 9))
        + "\n#### 9. 截断标题1...\n#### 10. 截断标题2…\n"
        + "**总结**：重复一行\n"
        + "**deepseek-v4-1-flash-260910 分析：**\n"
        + "*分析模型：deepseek-v4-1-flash-260910*\n"
    )
    ok_bad, detail_bad, m_bad = H.check_quality_readability(md_20pct)
    assert ok_bad is False
    assert m_bad["summary_lines"] == 1
    assert m_bad["analysis_header_lines"] == 1
    assert m_bad["model_name_count"] == 2
    assert "标题截断率" in detail_bad


def test_q4_must_read_rules_and_demoted_enum():
    # 必读=0 有原因通过，无原因失败
    md_zero_ok = (
        "| 🔴 必读 | 0 | 无 |\n\n- 今日无必读：当日有效长文均未满足可核数据门槛。\n"
    )
    assert H.check_quality_must_read(md_zero_ok)[0] is True

    md_zero_bad = "| 🔴 必读 | 0 | 无 |\n\n## 四、文章详情\n"
    ok_z, detail_z, _ = H.check_quality_must_read(md_zero_bad)
    assert ok_z is False
    assert "未说明原因" in detail_z

    # 同作者必读 >1 + 必读含转载降级 + 非法降级理由
    md_bad = """| 🔴 必读 | 2 | 说明 |

### 🔴 必读

#### 1. 必读一
- **作者**：海豚研究君
- **降级**：转载/汇编

#### 2. 必读二
- **作者**：海豚研究君
- **降级**：随便编造的理由
"""
    ok_b, detail_b, m_b = H.check_quality_must_read(md_bad)
    assert ok_b is False
    assert m_b["must_has_reprint_demote"] is True
    assert m_b["duplicate_must_read_authors"] == {"海豚研究君": 2}
    assert "随便编造的理由" in m_b["invalid_demotions"]
    assert "同作者超过 1 篇" in detail_b

    # 覆盖全部冻结降级前缀（含 LLM 分析失败 / 分析超时 / 晒收益 等）
    md_all_valid_demotes = (
        "| 🔴 必读 | 0 | 无 |\n- 今日无必读：全部降级\n"
        "- **降级**：转载/汇编\n"
        "- **降级**：晒收益/账户流水\n"
        "- **降级**：同账号限额\n"
        "- **降级**：无硬数据\n"
        "- **降级**：同事件合并\n"
        "- **降级**：正文过短\n"
        "- **降级**：分析超时\n"
        "- **降级**：分析失败\n"
        "- **降级**：LLM 分析失败\n"
    )
    assert H.check_quality_must_read(md_all_valid_demotes)[0] is True


def test_quality_no_log_flag_does_not_write(tmp_path: Path):
    report_dir = tmp_path / "daily_reports_v2"
    report_dir.mkdir()
    (report_dir / "2026-12-25.md").write_text(GOOD_V2_MD, encoding="utf-8")
    qlog = tmp_path / "quality_log.jsonl"

    rc = H.main(
        [
            "--quality",
            "--json",
            "--date",
            "2026-12-25",
            "--report-dir",
            str(report_dir),
            "--quality-log",
            str(qlog),
            "--no-log",
        ]
    )
    assert rc == 0
    assert not qlog.exists()


def test_quality_detects_known_issues_on_legacy_2026_12_25_report():
    """对 2026-12-25 旧报告跑 --quality --no-log，必须报出已知历史问题。"""
    md_path = ROOT / "data/daily_reports/2026-12-25.md"
    if not md_path.exists():
        pytest.skip("2026-12-25.md not present")
    res = H.run_quality_checks("2026-12-25", write_log=False)
    assert res["ok"] is False
    by_id = {c["id"]: c for c in res["checks"]}
    # Q1 mtime 08:17 <= 08:20 → True
    assert by_id["Q1"]["ok"] is True
    # Q2 缺少首部覆盖声明 → False
    assert by_id["Q2"]["ok"] is False
    # Q3 标题截断 6/6=100%、总结行 6、分析行 6、模型名 7 → False
    assert by_id["Q3"]["ok"] is False
    assert res["metrics"]["summary_lines"] == 6
    assert res["metrics"]["analysis_header_lines"] == 6
    assert res["metrics"]["model_name_count"] == 7


@pytest.mark.parametrize("date_str", ["2026-12-25", "2026-11-29"])
def test_legacy_json_mode_stays_healthy_on_real_dates(date_str: str):
    """原 --json 产物哨对 12-25 与 11-29 必须保持 healthy=true、exit 0。"""
    md_path = ROOT / "data/daily_reports" / f"{date_str}.md"
    if not md_path.exists():
        pytest.skip(f"{date_str}.md not present")
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/check_daily_health.py"),
            "--json",
            "--date",
            date_str,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["healthy"] is True
