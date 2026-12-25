"""T2-5 单元测试：generate_report_v2.py 入口 + 并发 4 + run_meta + 影子隔离 + run_daily.sh 开关."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import generate_report_v2 as gr2  # noqa: E402


def _make_sample_data_dir(tmp_path: Path, date_str: str, count: int = 4) -> Path:
    data_dir = tmp_path / "data"
    (data_dir / "daily_reports").mkdir(parents=True)
    articles_index: dict[str, dict] = {}
    for i in range(1, count + 1):
        uid = str(100000 + i)
        aid = str(900000 + i)
        user_dir = data_dir / uid
        user_dir.mkdir(parents=True, exist_ok=True)
        md_file = user_dir / f"{aid}.md"
        body = (
            f"# 真标题第{i}篇：深度拆解核心资产\n\n"
            + f"正文分析第{i}篇，包含详细财务数据与估值逻辑，营收增长 25%，自由现金流 100 亿元。"
            * 12
        )
        raw_md = "\n".join(
            [
                f"# 列表截断旧标题第{i}篇 $腾讯控股(00700.HK)$ 正文粘连...",
                "",
                f"> 作者：大V{i} | 发布时间：昨天 15:30",
                "> 点赞：0 | 评论：0",
                f"> 原文链接：https://xueqiu.com/{uid}/{aid}",
                "",
                "---",
                "",
                body,
                "",
                "---",
                "",
                f"*爬取时间：{date_str} 08:05:00*",
            ]
        )
        md_file.write_text(raw_md, encoding="utf-8")
        articles_index[f"{uid}_{aid}"] = {
            "article_id": aid,
            "user_id": uid,
            "title": f"列表截断旧标题第{i}篇 $腾讯控股(00700.HK)$ 正文粘连...",
            "author": f"大V{i}",
            "publish_time": "昨天 15:30",
            "crawl_time": f"{date_str}T08:05:00",
            "filepath": str(md_file),
        }
    (data_dir / "index.json").write_text(
        json.dumps({"articles": articles_index}, ensure_ascii=False),
        encoding="utf-8",
    )
    (data_dir / ".last_crawl_stats.json").write_text(
        json.dumps(
            {
                "date": date_str,
                "total_users": 17,
                "successful": 17,
                "failed": 0,
                "new_articles": count,
                "blocked_articles": 0,
            }
        ),
        encoding="utf-8",
    )
    return data_dir


class _FakeAnalyzer:
    model_name = "deepseek-v4-1-flash-260910"

    def __init__(
        self, delay: float = 0.0, tokens_per_call: tuple[int, int] = (2000, 1000)
    ):
        self.delay = delay
        self.tokens_per_call = tokens_per_call
        self._lock = threading.Lock()
        self.active = 0
        self.peak_active = 0
        self.stats = {"total_calls": 0, "input_tokens": 0, "output_tokens": 0}

    def analyze_article(self, article: dict) -> dict:
        with self._lock:
            self.active += 1
            self.peak_active = max(self.peak_active, self.active)
        try:
            if self.delay > 0:
                time.sleep(self.delay)
        finally:
            with self._lock:
                self.active -= 1
                self.stats["total_calls"] += 1
                self.stats["input_tokens"] += self.tokens_per_call[0]
                self.stats["output_tokens"] += self.tokens_per_call[1]

        return {
            "quality_passed": True,
            "issues": [],
            "priority": "must_read"
            if article["user_id"].endswith("1")
            else "worth_reading",
            "scores": {"total": 72 if article["user_id"].endswith("1") else 48},
            "demoted": None,
            "truncated": article.get("truncated", False),
            "truncated_at": article.get("truncated_at"),
            "analysis": {
                "summary": f"{article['author']}核心结论：现金流与估值匹配度良好",
                "category": "公司研究",
                "topic_category": "科技/AI/互联网",
                "related_stocks": ["腾讯控股(00700.HK)"],
                "importance": 4,
                "event_key": "",
                "verifiable_facts": [
                    {
                        "fact": "自由现金流",
                        "value": "100",
                        "unit": "亿元",
                        "quote": "自由现金流 100 亿元",
                    }
                ],
                "core_points": [f"{article['author']}指出公司自由现金流稳健增长。"],
                "deep_analysis": {
                    "business_quality": "平台生态护城河稳固。",
                    "management": "回购分红节奏清晰。",
                    "key_risks": "竞争加剧与宏观波动。",
                    "competitive_position": "领先优势稳定。",
                    "outlook": "跟踪下季利润率。",
                },
            },
        }

    def get_stats(self) -> dict:
        return dict(self.stats)


def test_shadow_mode_strict_isolation_and_h1_title_and_html(tmp_path: Path):
    """影子模式仅写 daily_reports_v2/ 和影子 run_meta，绝不触碰生产 daily_reports/ 与生产 run_meta."""
    date_str = "2026-12-25"
    data_dir = _make_sample_data_dir(tmp_path, date_str, count=4)
    prod_md = data_dir / "daily_reports" / f"{date_str}.md"
    prod_md.write_text("V1 PROD REPORT KEEP INTACT", encoding="utf-8")
    prod_meta = data_dir / ".last_run_meta.json"
    prod_meta.write_text('{"prod": true}', encoding="utf-8")

    fake = _FakeAnalyzer()
    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=True,
        concurrency=4,
        deadline_time="off",
        crawl_seconds=512.3,
        analyzer=fake,
    )

    # 生产文件原封不动
    assert prod_md.read_text(encoding="utf-8") == "V1 PROD REPORT KEEP INTACT"
    assert json.loads(prod_meta.read_text(encoding="utf-8")) == {"prod": True}

    # 影子产物齐全
    shadow_dir = data_dir / "daily_reports_v2"
    assert Path(res["md_path"]) == shadow_dir / f"{date_str}.md"
    assert Path(res["json_path"]) == shadow_dir / f"{date_str}.json"
    assert Path(res["html_path"]) == shadow_dir / f"{date_str}.html"
    assert Path(res["run_meta_path"]) == shadow_dir / ".last_run_meta.json"
    assert (shadow_dir / f"{date_str}.md").exists()
    assert (shadow_dir / f"{date_str}.json").exists()
    assert (shadow_dir / f"{date_str}.html").exists()

    # T1-1 正文 H1 真标题已生效，且 T1-4 相对时间已转绝对时间展示
    md_text = res["report_md"]
    assert "真标题第1篇：深度拆解核心资产" in md_text
    assert "列表截断旧标题" not in md_text
    assert "12-24 15:30" in md_text

    # run_meta 关键字段齐全
    meta = json.loads((shadow_dir / ".last_run_meta.json").read_text(encoding="utf-8"))
    assert meta["report_version"] == "v2"
    assert meta["shadow"] is True
    assert meta["crawl_seconds"] == 512.3
    assert meta["concurrency"] == 4
    assert meta["llm_calls"] == 4
    assert meta["tokens_in"] == 8000
    assert meta["tokens_out"] == 4000
    assert meta["tokens_total"] == 12000
    assert meta["token_budget_warn"] is False
    assert meta["html_ok"] is True
    assert meta["must_read"] == 1
    assert meta["worth_reading"] == 3


def test_concurrency_4_runs_parallel_and_preserves_order(tmp_path: Path):
    """并发 4 应真正并行执行 12 篇文章，耗时远低于串行 12×delay."""
    date_str = "2026-12-25"
    data_dir = _make_sample_data_dir(tmp_path, date_str, count=12)
    fake = _FakeAnalyzer(delay=0.08)

    t0 = time.monotonic()
    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=True,
        concurrency=4,
        deadline_time="off",
        enable_html=False,
        analyzer=fake,
    )
    elapsed = time.monotonic() - t0

    assert fake.peak_active >= 2, f"期望并发执行，实测峰值并发 {fake.peak_active}"
    assert elapsed < 0.75, f"并发 4 跑 12×0.08s 不应超过 0.75s，实测 {elapsed:.2f}s"
    assert res["run_meta"]["llm_calls"] == 12
    assert res["run_meta"]["html_ok"] is False


def test_sla_timeout_demotes_unfinished_and_writes_partial_report(tmp_path: Path):
    """SLA 守卫超时后，未完成文章降级 analysis_timeout 并在首屏声明缺片."""
    date_str = "2026-12-25"
    data_dir = _make_sample_data_dir(tmp_path, date_str, count=6)
    # 每篇耗时 0.4s，并发 2，总限 0.15s → 必然触发超时
    fake = _FakeAnalyzer(delay=0.4)

    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=True,
        concurrency=2,
        max_runtime_seconds=0.15,
        enable_html=False,
        analyzer=fake,
    )

    assert res["run_meta"]["analysis_timed_out_count"] > 0
    assert Path(res["md_path"]).exists()
    assert "缺片声明" in res["report_md"]
    assert "分析超时" in res["report_md"]


def test_zero_articles_preserves_existing_good_report(tmp_path: Path):
    """0 新增时不覆盖当天已有非空日报（C-1 回归）."""
    date_str = "2026-12-25"
    data_dir = tmp_path / "data"
    (data_dir / "daily_reports").mkdir(parents=True)
    (data_dir / "index.json").write_text('{"articles": {}}', encoding="utf-8")

    existing = data_dir / "daily_reports" / f"{date_str}.md"
    existing.write_text("# 📊 价值投资日报\n已有完整日报内容", encoding="utf-8")

    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=False,
        deadline_time="off",
    )

    assert res["preserved_existing"] is True
    assert existing.read_text(encoding="utf-8") == "# 📊 价值投资日报\n已有完整日报内容"


def test_zero_articles_without_existing_writes_valid_min_report_and_no_llm(
    tmp_path: Path,
):
    """0 新增且无已有文件时写最小合法报告、json 和 run_meta，且不调 LLM."""
    date_str = "2026-12-25"
    data_dir = tmp_path / "data"
    (data_dir / "daily_reports").mkdir(parents=True)
    (data_dir / "index.json").write_text('{"articles": {}}', encoding="utf-8")

    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=False,
        deadline_time="off",
        enable_html=False,
    )
    assert res["preserved_existing"] is False
    assert Path(res["md_path"]).exists()
    assert Path(res["json_path"]).exists()
    assert Path(res["run_meta_path"]).exists()
    assert res["run_meta"]["llm_calls"] == 0
    assert "今日无新增文章" in res["report_md"]


def test_token_budget_warn_triggered_at_70k(tmp_path: Path):
    date_str = "2026-12-25"
    data_dir = _make_sample_data_dir(tmp_path, date_str, count=2)
    fake = _FakeAnalyzer(tokens_per_call=(25000, 15000))  # 2 × 40k = 80k >= 70k

    res = gr2.generate_today_report_v2(
        data_dir=data_dir,
        date=date_str,
        shadow=True,
        deadline_time="off",
        enable_html=False,
        analyzer=fake,
    )
    assert res["run_meta"]["tokens_total"] == 80000
    assert res["run_meta"]["token_budget_warn"] is True


def test_run_daily_sh_syntax_and_shadow_branch_skips_all_external_publish(
    tmp_path: Path,
):
    """核心红线单测：run_daily.sh 在 REPORT_VERSION=v2 + REPORT_V2_SHADOW=1 时绝对跳过 IMA/KB/飞书."""
    run_daily_src = PROJECT_ROOT / "scripts" / "run_daily.sh"
    # 1. bash -n 语法检查
    chk = subprocess.run(
        ["bash", "-n", str(run_daily_src)], capture_output=True, text=True
    )
    assert chk.returncode == 0, chk.stderr

    # 2. 在沙箱目录搭建隔离的假项目树，验证分支调度与红线隔离（绝不触碰真实仓库与外部接口）
    sandbox = tmp_path / "repo"
    (sandbox / "scripts").mkdir(parents=True)
    (sandbox / "logs").mkdir(parents=True)
    shutil.copy2(run_daily_src, sandbox / "scripts" / "run_daily.sh")

    call_log = sandbox / "calls.log"
    fake_py = sandbox / "fake_python.sh"
    fake_py.write_text(
        f"""#!/bin/bash
echo "PY $*" >> "{call_log}"
if [[ "$*" == *"publish_daily_report.py"* ]]; then
  echo "https://ima.qq.com/note/fake123456"
fi
exit 0
""",
        encoding="utf-8",
    )
    fake_py.chmod(fake_py.stat().st_mode | stat.S_IEXEC)

    # 2a. REPORT_VERSION=v2 + REPORT_V2_SHADOW=1：只调 generate_report_v2.py --shadow，绝对不调发布/同步/飞书
    env_shadow = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHON_BIN": str(fake_py),
        "REPORT_VERSION": "v2",
        "REPORT_V2_SHADOW": "1",
        "ANALYSIS_CONCURRENCY": "4",
        "ANALYSIS_DEADLINE": "08:17",
    }
    p_shadow = subprocess.run(
        ["bash", str(sandbox / "scripts" / "run_daily.sh"), "--skip-crawl"],
        env=env_shadow,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_shadow.returncode == 0, p_shadow.stderr
    calls_shadow = call_log.read_text(encoding="utf-8")
    assert "scripts/generate_report_v2.py" in calls_shadow
    assert "--shadow" in calls_shadow
    assert "publish_daily_report.py" not in calls_shadow
    assert "sync_raw_articles_to_ima.py" not in calls_shadow
    assert "push_feishu.py" not in calls_shadow

    # 2b. REPORT_VERSION=v1：保持走 V1 generate_report.py
    call_log.unlink()
    env_v1 = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHON_BIN": str(fake_py),
        "REPORT_VERSION": "v1",
    }
    p_v1 = subprocess.run(
        ["bash", str(sandbox / "scripts" / "run_daily.sh"), "--skip-crawl"],
        env=env_v1,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_v1.returncode == 0, p_v1.stderr
    calls_v1 = call_log.read_text(encoding="utf-8")
    assert "scripts/generate_report.py" in calls_v1
    assert "scripts/generate_report_v2.py" not in calls_v1

    # 2c. 非法 REPORT_VERSION 立即非零退出且不留锁
    env_bad = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(tmp_path),
        "PYTHON_BIN": str(fake_py),
        "REPORT_VERSION": "v99",
    }
    p_bad = subprocess.run(
        ["bash", str(sandbox / "scripts" / "run_daily.sh"), "--skip-crawl"],
        env=env_bad,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert p_bad.returncode != 0
    assert not (sandbox / ".cron_running.lock").exists()
