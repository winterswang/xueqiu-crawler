"""T3-1 HTML 加强版（Q4=C）单测与 2026-12-25 真实日报回放验证。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.report_v2.render_html import (
    estimate_reading_stats,
    is_html_export_enabled,
    render_report_html_from_md,
    write_report_html,
)

SAMPLE_V2_MD = """# 📊 价值投资日报 · 2026-12-25（周五）

> **覆盖声明**：启用账号 17/17 有结果（成功 8 / 无更新 7 / 重复 2 / 失败 0）· 新增 13 篇 · 数据截至 08:17

- [一、今日要点](#一今日要点) · [四、文章详情](#四文章详情)

## 一、今日要点

1. **SpaceX 2500 亿采购英伟达芯片** — 海豚研究君：短期双赢但长尾风险自担 · [原文](https://xueqiu.com/6249637706/422186884)

## 二、优先级分类

| 优先级 | 数量 | 说明 |
|---|---|---|
| 🔴 必读 | 1 | 高质量长文 |
| 🟡 值得关注 | 1 | 有价值观点 |
| 📰 市场资讯 | 0 | 资讯 |
| 🔵 参考 | 2 | 短帖 |

## 三、📌 今日核心观点速览

### 🔴 核心观点

- **海豚研究君**「SpaceX(SPCX)」：2500 亿采购算力豪赌 [原文](https://xueqiu.com/6249637706/422186884)

### ⚠️ 风险与机会

- → 见各篇「关键风险」。

## 四、文章详情

### 🔴 必读

#### 1. 2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？

- **作者**：海豚研究君 · **发布**：12-24 15:50 · **链接**：https://xueqiu.com/6249637706/422186884
- **相关股票**：SpaceX(SPCX), 英伟达(NVDA)（市场：美股）
- **可核数据**：2500 亿美元采购 —「明年计划向英伟达采购约 2500 亿」

**核心观点：**
  1. 采购规模与 10GW 目标基本对得上。
  2. 资金缺口约 1650 亿美元。

**深度评价（价值投资视角）：**

📍 **商业模式**
  重资产算力租赁模式，依赖芯片折扣与工程降本。

### 🟡 值得关注

#### 1. 量子科技行业深度梳理

- **作者**：慧博 · **发布**：12-24 18:10 · **链接**：https://xueqiu.com/3966435964/422192206
- **降级**：转载/汇编类，封顶「值得关注」

**核心观点：**
  1. 六条路线并行竞争，尚未收敛。

**深度评价（价值投资视角）：**

📍 **竞争格局**
  海外在容错路线图上领先，国内在量子通信链条较完整。

### 🔵 参考

1. [眼光真准](https://xueqiu.com/1936609590/422205957)（逸修1）— ⚠️ 正文为空或过短(64字符)
2. [巨龙铜矿再增储 580 万吨](https://xueqiu.com/3452146899/422143919)（吉吉Queen）— 增储摊薄单吨对价

## 附录：数据质量与生成信息

- 覆盖：17/17；缺片：无
- 分析统计：调用 12 次 · token 51,200 · 耗时 92s
- 本报告为个人研究线索整理，不构成投资建议。

*报告生成时间：2026-12-25 08:17:45*
*分析模型：deepseek-v4-1-flash-260910*
"""


def test_html_contains_core_structure_and_q4c_enhancements():
    out = render_report_html_from_md(SAMPLE_V2_MD, date="2026-12-25")

    assert "<!DOCTYPE html>" in out
    assert "viewport" in out
    # 目录与阅读时长
    assert 'id="toc-nav"' in out
    assert "toc-mobile" in out
    assert "约 " in out and "分钟" in out
    # Q4=C 加强项：搜索、暗色模式、三档字号、打印样式
    assert 'id="search-input"' in out
    assert "search-hit" in out
    assert 'id="btn-theme"' in out
    assert 'data-theme="dark"' in out
    assert 'data-set-font="sm"' in out
    assert 'data-set-font="md"' in out
    assert 'data-set-font="lg"' in out
    assert "@media print" in out
    assert "beforeprint" in out
    # 原帖链接新窗口打开且带 noopener
    assert (
        'href="https://xueqiu.com/6249637706/422186884" target="_blank" rel="noopener noreferrer"'
        in out
    )


def test_html_has_no_external_stylesheet_or_script_resources():
    out = render_report_html_from_md(SAMPLE_V2_MD, date="2026-12-25")
    assert not re.search(r"<link[^>]+href=", out, flags=re.IGNORECASE)
    assert not re.search(r"<script[^>]+src=", out, flags=re.IGNORECASE)
    assert "@import" not in out


def test_folding_rules_must_read_open_worth_deep_folded_reference_folded():
    out = render_report_html_from_md(SAMPLE_V2_MD, date="2026-12-25")

    # 必读卡片默认展开，且深度评价不折叠
    m_must = re.search(
        r'<details open class="article-card priority-must-read.*?</details>',
        out,
        flags=re.DOTALL,
    )
    assert m_must is not None
    assert "class=\"deep-eval\"" not in m_must.group(0)
    assert "重资产算力租赁模式" in m_must.group(0)

    # 值得关注卡片展开，但深度评价折入 <details class="deep-eval">（无 open 属性）
    m_worth = re.search(
        r'<details open class="article-card priority-worth-reading.*?</details>\s*</div>\s*</details>',
        out,
        flags=re.DOTALL,
    )
    assert m_worth is not None
    assert '<details class="deep-eval" data-default-open="false">' in m_worth.group(0)
    assert "海外在容错路线图上领先" in m_worth.group(0)

    # 参考段整体默认折叠（无 open 属性）并带篇数
    assert '<details class="section-fold priority-reference"' in out
    assert "🔵 参考（2 篇）" in out
    # 附录默认折叠
    assert (
        '<details class="section-fold appendix-fold" data-default-open="false">' in out
    )


def test_html_escapes_script_injection():
    evil_md = "# 标题 <script>alert(1)</script>\n\n## 一、要点\n\n<img src=x onerror=alert(1)>"
    out = render_report_html_from_md(evil_md, date="2026-12-25")
    assert "<script>alert(1)</script>" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "<img src=x onerror=alert(1)>" not in out


def test_switch_report_v2_html_zero_skips_file_write(tmp_path: Path):
    assert is_html_export_enabled({"REPORT_V2_HTML": "1"}) is True
    assert is_html_export_enabled({"REPORT_V2_HTML": "0"}) is False
    assert is_html_export_enabled({"REPORT_V2_HTML": "false"}) is False

    target = tmp_path / "2026-12-25.html"
    assert (
        write_report_html(SAMPLE_V2_MD, target, date="2026-12-25", enabled=False)
        is None
    )
    assert not target.exists()

    written = write_report_html(SAMPLE_V2_MD, target, date="2026-12-25", enabled=True)
    assert written == target
    assert target.exists() and target.stat().st_size > 4000


def test_reading_stats_minimum_one_minute():
    chars, mins = estimate_reading_stats("短文测试")
    assert chars == 4
    assert mins == 1
    chars2, mins2 = estimate_reading_stats("字" * 1601)
    assert chars2 == 1601
    assert mins2 == 5


def test_replay_2026_12_25_real_report():
    """用 2026-12-25 真实落盘日报做回放验证。"""
    md_path = Path("data/daily_reports/2026-12-25.md")
    if not md_path.exists():
        pytest.skip("2026-12-25.md not present")
    md_text = md_path.read_text(encoding="utf-8")
    out = render_report_html_from_md(
        md_text,
        date="2026-12-25",
        meta={"coverage": {"enabled_accounts": 17, "successful": 17, "failed": 0}},
    )

    assert len(out) > 20000
    # 2 篇必读 + 4 篇值得关注均被渲染为卡片
    assert out.count('data-priority="must_read"') == 2
    assert out.count('data-priority="worth_reading"') == 4
    # 值得关注 4 篇都有深度评价折叠
    assert out.count('class="deep-eval"') == 4
    # 参考段折叠并标出 7 篇
    assert "🔵 参考（7 篇）" in out
    # 覆盖徽章生效
    assert "覆盖 17/17" in out
    # 零外链资源
    assert not re.search(r"<link[^>]+href=", out, flags=re.IGNORECASE)
    assert not re.search(r"<script[^>]+src=", out, flags=re.IGNORECASE)
