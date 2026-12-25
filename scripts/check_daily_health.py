#!/usr/bin/env python3
"""价值投资日报 产物哨 —— 判断「今天这条链到底成了没有」，及 V2.0 质量线（--quality）。

为什么需要它（2026-11-12）：
  知识库原文同步 10-23~11-12 连续 21 天 100% 失败（KB_ID 失效 → 220004），
  但 run_daily.sh 每天 exit 0、hermes 记 completed successfully、cron-watch 里
  grep 不到 xueqiu —— 四层全断，21 天无人知晓。
  同类还查出 4 次「日报文件不存在」→ 笔记链接为空，同样静默。

设计原则（沿用 B1 产期哨的教训）：
  **看产物，不看心跳**。调度器说 success 不算数，只有「今天的日报文件在、
  链接在、原文真进了库」才算数。三条都是可离线复核的事实。

默认判据（三条全过才算健康，向后兼容不变）：
  1. 日报产物：data/daily_reports/<date>.md 存在、>1KB、mtime 不早于当日 08:00
  2. 笔记链接：logs/cron_daily.log 里 <date> 那天取到过 ima.qq.com/note/<id>
  3. 原文入库：当日入选文章在 data/.ima_raw_sync_state.json 里都有 media_id
     （当日无入选文章时跳过此条，视为通过）

V2.0 质量线（--quality，旁路 4 检 + 每日一行 data/quality_log.jsonl）：
  Q1 SLA：md mtime ≤ 当日 08:20（影子回放模式按 sla_ok / 耗时口径）
  Q2 覆盖：首部有「覆盖声明」；failed>0 或 blocked_articles>0 时须有「缺片」行
  Q3 可读性：#### N. 标题截断率 ≤10%；**总结**行 =0；**… 分析：**行 =0；模型名 ≤1
  Q4 必读：表格数 == 实际篇数；0 篇须写原因；必读无「降级：转载」且无同作者 >1；降级理由合法

退出码：
  0 = 全过
  3 = 有判据不通过（输出逐条原因）
  2 = 用法错误
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

PROJECT = Path(__file__).resolve().parent.parent
DAILY = PROJECT / "data" / "daily_reports"
STATE = PROJECT / "data" / ".ima_raw_sync_state.json"
LOG = PROJECT / "logs" / "cron_daily.log"
CRAWL_STATS = PROJECT / "data" / ".last_crawl_stats.json"
RUN_META = PROJECT / "data" / ".last_run_meta.json"
QUALITY_LOG = PROJECT / "data" / "quality_log.jsonl"

PUBLISH_HOUR = 8  # 08:00 应该开始出产物
GRACE_MIN = 90  # 08:00 起 90 分钟内容忍（爬取+14 次 LLM 调用，实测 27~38 分钟）
SLA_HOUR = 8
SLA_MINUTE = 20

# 冻结的合法降级理由中文前缀（优先与 report_v2.schema.DEMOTED_REASON_LABELS 对齐）
_FALLBACK_DEMOTED_PREFIXES: tuple[str, ...] = (
    "转载/汇编",
    "晒收益",
    "同账号限额",
    "无硬数据",
    "同事件合并",
    "正文过短",
    "分析超时",
    "分析失败",
    "LLM 分析失败",
)


def _valid_demoted_prefixes() -> tuple[str, ...]:
    prefixes = set(_FALLBACK_DEMOTED_PREFIXES)
    try:
        sys.path.insert(0, str(PROJECT / "scripts"))
        from report_v2.schema import DEMOTED_REASON_LABELS

        for val in DEMOTED_REASON_LABELS.values():
            if isinstance(val, str) and val.strip():
                prefixes.add(val.strip())
    except Exception:
        pass
    return tuple(sorted(prefixes))


def _resolve_default_model_name() -> str:
    try:
        sys.path.insert(0, str(PROJECT / "scripts"))
        from llm_config import resolve_model

        return str(resolve_model() or "").strip()
    except Exception:
        return ""


def before_due(date_str, now):
    """当天、但还没到产出时刻（08:00 + 宽限）→ 不该判产物缺失。

    2026-11-13 事故：产出作业 08:00 才跑，而这个检查会被 cron-watch 在
    00:00 调起。那时今天的日报和日志必然都不存在，于是两条判据同时失败，
    每天 00:00 必报一次 P1「发布失败」。更糟的是产物 08:24 出来之后，
    这条告警**不会自动撤销**，一直躺在队列里，直到下一次推送才发出——
    主人 09:20 收到的是「4 小时前就已经自愈」的告警。

    判据：只有「当天 + 尚未到点」才豁免；查历史日期或已过点一律照常判。
    """
    if date_str != now.strftime("%Y-%m-%d"):
        return False
    due = now.replace(hour=PUBLISH_HOUR, minute=0, second=0, microsecond=0) + timedelta(
        minutes=GRACE_MIN
    )
    return now < due


def check_report(date_str, now):
    """判据 1：日报文件存在、非空、且是今天这批生成的。"""
    p = DAILY / f"{date_str}.md"
    if not p.exists():
        return False, f"日报文件不存在: {p}"
    size = p.stat().st_size
    if size < 1000:
        return False, f"日报文件过小（{size} 字节），疑似半截产物"
    mtime = datetime.fromtimestamp(p.stat().st_mtime)
    due = datetime.strptime(date_str, "%Y-%m-%d").replace(hour=PUBLISH_HOUR)
    if mtime < due:
        # 当天还在宽限期内 → 报「未生成」而不是「残留」，免得把正常延迟说成事故
        if date_str == now.strftime("%Y-%m-%d") and now < due + timedelta(
            minutes=GRACE_MIN
        ):
            return (
                False,
                f"当日日报尚未生成（{PUBLISH_HOUR:02d}:00 + {GRACE_MIN} 分钟宽限期内）",
            )
        return (
            False,
            (
                f"日报 mtime {mtime:%Y-%m-%d %H:%M} 早于当日 {PUBLISH_HOUR:02d}:00，"
                "可能是昨天残留"
            ),
        )
    return True, f"日报 {size:,} 字节，{mtime:%H:%M} 生成"


def check_note(date_str):
    """判据 2：当天日志里取到过 IMA 笔记链接。空链接 = 发布失败（历史 4 次）。"""
    if not LOG.exists():
        return False, f"日志不存在: {LOG}"
    pat = re.compile(
        rf"^{re.escape(date_str)}.*IMA 笔记: (https://ima\.qq\.com/note/[A-Za-z0-9]+)"
    )
    found = None
    with open(LOG, encoding="utf-8", errors="replace") as f:
        for line in f:
            if not line.startswith(date_str):
                continue
            m = pat.search(line)
            if m:
                found = m.group(1)
    if not found:
        return False, f"{date_str} 的日志里没有任何 IMA 笔记链接 —— 发布失败"
    return True, found


def check_uploads(date_str, settle_after=None):
    """判据 3：当日入选文章全部拿到 media_id。

    `settle_after`：日报刚生成的一段时间内，同步本来就没跑完，
    此时未入库是「进行中」而不是「失败」。不给宽限期的话，巡检撞上
    08:00~08:40 那段流水线就会误报 P1 —— 这正是会把人训练成忽略告警的噪音。
    """
    if not STATE.exists():
        return False, f"同步台账不存在: {STATE}"
    try:
        d = json.load(open(STATE, encoding="utf-8"))
    except Exception as exc:
        return False, f"同步台账无法解析: {exc}"
    today = {k: v for k, v in d.items() if k.startswith(date_str + ":")}
    if not today:
        return True, "当日无入选文章（跳过）"
    # 只判「日报入选型」键（date:uid:pid）。hot_posts 型是 2026-10 之前旧链路留下的
    # 路径键，原文早已清理、不可回补；把它们计入只会让那几天永远假红，
    # 掩盖真正该报的新问题。
    current = {k: v for k, v in today.items() if k.count(":") == 2}
    if current:
        today = current
    ok = [
        k
        for k, v in today.items()
        if v.get("media_id") and v.get("media_id") != "history_marked"
    ]
    bad = [k for k, v in today.items() if k not in ok]
    if bad:
        if settle_after and datetime.now() < settle_after:
            return True, (
                f"同步进行中：{len(bad)}/{len(today)} 篇待入库"
                f"（宽限至 {settle_after:%H:%M}）"
            )
        sample = bad[0].split(":", 1)[-1]
        return False, f"{len(bad)}/{len(today)} 篇未入库（例: {sample}）"
    return True, f"{len(ok)}/{len(today)} 篇已入库"


# ── V2.0 质量线（--quality，Q1–Q4 + quality_log.jsonl） ───────────────────


def _load_json_safe(path: Path | None) -> dict[str, Any] | None:
    if path is None or not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def check_quality_sla(
    date_str: str,
    report_path: Path,
    *,
    sidecar: dict[str, Any] | None = None,
    run_meta: dict[str, Any] | None = None,
    is_shadow_dir: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    """Q1 SLA：md mtime ≤ 当日 08:20（影子回放按 shadow 标志 / run_meta.sla_ok 判）。"""
    if not report_path.exists():
        return False, f"日报文件不存在: {report_path}", {"sla_ok": False}

    mtime = datetime.fromtimestamp(report_path.stat().st_mtime)
    deadline = datetime.strptime(date_str, "%Y-%m-%d").replace(
        hour=SLA_HOUR, minute=SLA_MINUTE, second=59
    )
    earliest = datetime.strptime(date_str, "%Y-%m-%d").replace(
        hour=PUBLISH_HOUR, minute=0, second=0
    )

    is_shadow = bool(
        is_shadow_dir
        or (sidecar and sidecar.get("shadow"))
        or (run_meta and run_meta.get("shadow"))
    )

    if is_shadow:
        if run_meta and run_meta.get("date") == date_str and "sla_ok" in run_meta:
            ok = bool(run_meta["sla_ok"])
            return (
                ok,
                f"影子回放 run_meta.sla_ok={ok}（mtime {mtime:%H:%M}）",
                {
                    "sla_ok": ok,
                    "mtime": mtime.isoformat(timespec="seconds"),
                    "shadow": True,
                },
            )
        if (
            sidecar
            and isinstance(sidecar.get("metrics"), dict)
            and "sla_ok" in sidecar["metrics"]
        ):
            ok = bool(sidecar["metrics"]["sla_ok"])
            return (
                ok,
                f"影子回放 sidecar.sla_ok={ok}（mtime {mtime:%H:%M}）",
                {
                    "sla_ok": ok,
                    "mtime": mtime.isoformat(timespec="seconds"),
                    "shadow": True,
                },
            )
        # 影子目录离线回放无墙钟 08:20 约束，文件生成即通过并注明 shadow
        return (
            True,
            f"影子回放产物就绪（mtime {mtime:%H:%M}，离线回放豁免 08:20 墙钟）",
            {
                "sla_ok": True,
                "mtime": mtime.isoformat(timespec="seconds"),
                "shadow": True,
            },
        )

    if mtime < earliest:
        return (
            False,
            f"mtime {mtime:%Y-%m-%d %H:%M} 早于当日 {PUBLISH_HOUR:02d}:00",
            {"sla_ok": False, "mtime": mtime.isoformat(timespec="seconds")},
        )
    if mtime > deadline:
        return (
            False,
            f"mtime {mtime:%Y-%m-%d %H:%M} 晚于 SLA {SLA_HOUR:02d}:{SLA_MINUTE:02d}",
            {"sla_ok": False, "mtime": mtime.isoformat(timespec="seconds")},
        )
    return (
        True,
        f"mtime {mtime:%H:%M:%S} ≤ {SLA_HOUR:02d}:{SLA_MINUTE:02d}",
        {"sla_ok": True, "mtime": mtime.isoformat(timespec="seconds")},
    )


def check_quality_coverage(
    date_str: str,
    md_text: str,
    *,
    sidecar: dict[str, Any] | None = None,
    crawl_stats: dict[str, Any] | None = None,
) -> tuple[bool, str, dict[str, Any]]:
    """Q2 覆盖：首部有「覆盖声明」；有失败/被拦时须在首部出现「缺片」行。"""
    head_lines = "\n".join(md_text.splitlines()[:35])
    has_coverage_decl = "覆盖声明" in head_lines
    has_gap_decl = "缺片" in head_lines

    failed = 0
    blocked = 0
    if sidecar and isinstance(sidecar.get("coverage"), dict):
        cov = sidecar["coverage"]
        failed = int(cov.get("failed") or 0)
        blocked = int(cov.get("blocked_articles") or 0)
    elif crawl_stats and crawl_stats.get("date") == date_str:
        failed = int(crawl_stats.get("failed") or 0)
        blocked = int(crawl_stats.get("blocked_articles") or 0)
    else:
        # 兼容历史日报页脚 `*爬取状态：⚠️ 16/19 账号成功，1 个失败*`
        m_fail = re.search(r"爬取状态.*?(\d+)\s*个失败", md_text)
        if m_fail:
            failed = int(m_fail.group(1))

    needs_gap = failed > 0 or blocked > 0
    issues: list[str] = []
    if not has_coverage_decl:
        issues.append("首部缺少「覆盖声明」")
    if needs_gap and not has_gap_decl:
        issues.append(
            f"存在缺片（failed={failed}, blocked={blocked}）但首部缺少「缺片」行"
        )

    metrics = {
        "has_coverage_decl": has_coverage_decl,
        "has_gap_decl": has_gap_decl,
        "failed": failed,
        "blocked_articles": blocked,
    }
    if issues:
        return False, "；".join(issues), metrics
    gap_note = "，已声明缺片" if needs_gap else "，无缺片"
    return (
        True,
        f"首部含覆盖声明（failed={failed}, blocked={blocked}{gap_note}）",
        metrics,
    )


def check_quality_readability(
    md_text: str, *, model_name: str | None = None
) -> tuple[bool, str, dict[str, Any]]:
    """Q3 可读性：标题截断率 ≤10%；**总结**行 =0；**… 分析：**行 =0；模型名 ≤1。"""
    lines = md_text.splitlines()

    # 1. `#### N.` 标题截断率
    article_titles = [
        m.group(1).strip()
        for ln in lines
        if (m := re.match(r"^####\s+\d+\.\s+(.+?)\s*$", ln))
    ]
    truncated_titles = [
        t for t in article_titles if t.endswith("...") or t.endswith("…")
    ]
    title_total = len(article_titles)
    trunc_ratio = (len(truncated_titles) / title_total) if title_total else 0.0

    # 2. `**总结**：` 行计数
    summary_lines = sum(
        1 for ln in lines if re.match(r"^\*\*总结\*\*[:：]", ln.strip())
    )

    # 3. `**… 分析：**` 行计数
    analysis_header_lines = sum(
        1 for ln in lines if re.match(r"^\*\*[^\n*]+分析[:：]\*\*\s*$", ln.strip())
    )

    # 4. 模型名计数
    detected_model = model_name or ""
    if not detected_model:
        m_mod = re.search(r"\*分析模型[:：]\s*([^*\n]+?)\*", md_text)
        if m_mod:
            detected_model = m_mod.group(1).strip()
    if not detected_model:
        detected_model = _resolve_default_model_name()

    model_count = md_text.count(detected_model) if detected_model else 0

    issues: list[str] = []
    if trunc_ratio > 0.10:
        issues.append(
            f"标题截断率 {trunc_ratio:.0%}（{len(truncated_titles)}/{title_total}）> 10%"
        )
    if summary_lines > 0:
        issues.append(f"篇末「**总结**」行={summary_lines}（应为 0）")
    if analysis_header_lines > 0:
        issues.append(f"「**… 分析：**」行={analysis_header_lines}（应为 0）")
    if model_count > 1:
        issues.append(f"模型名({detected_model})出现 {model_count} 次（应 ≤1）")

    metrics = {
        "title_total": title_total,
        "title_truncated": len(truncated_titles),
        "title_truncated_ratio": round(trunc_ratio, 4),
        "summary_lines": summary_lines,
        "analysis_header_lines": analysis_header_lines,
        "model_name": detected_model,
        "model_name_count": model_count,
    }
    if issues:
        return False, "；".join(issues), metrics
    return (
        True,
        (
            f"截断 {len(truncated_titles)}/{title_total}({trunc_ratio:.0%})，"
            f"总结行 0，分析行 0，模型名 {model_count} 次"
        ),
        metrics,
    )


def _extract_section_text(md_text: str, h3_keyword: str) -> str:
    capture = False
    buf: list[str] = []
    for line in md_text.splitlines():
        if line.startswith("### "):
            if capture:
                break
            capture = h3_keyword in line
            continue
        if capture and line.startswith("## "):
            break
        if capture:
            buf.append(line)
    return "\n".join(buf)


def check_quality_must_read(md_text: str) -> tuple[bool, str, dict[str, Any]]:
    """Q4 必读：表数==篇数；0 篇须写原因；必读无「降级：转载」/同作者>1；降级枚举合法。"""
    # 1. 优先级表必读数量
    table_count: int | None = None
    for ln in md_text.splitlines():
        parts = [p.strip() for p in ln.split("|")]
        if len(parts) >= 3 and "🔴 必读" in parts[1]:
            try:
                table_count = int(parts[2])
                break
            except ValueError:
                pass

    # 2. 必读段实际篇数、作者与转载降级检查
    must_sec = _extract_section_text(md_text, "🔴 必读")
    must_headers = re.findall(r"^####\s+\d+\.\s+(.+)$", must_sec, flags=re.MULTILINE)
    actual_count = len(must_headers)

    # 提取必读段内每篇文章作者
    must_authors: list[str] = []
    for ln in must_sec.splitlines():
        m_a = re.search(r"\*\*作者\*\*[:：]\s*([^·\n|]+)", ln)
        if m_a:
            must_authors.append(m_a.group(1).strip())
    author_counts = Counter(must_authors)
    dup_authors = {a: c for a, c in author_counts.items() if c > 1}

    must_has_reprint_demote = bool(
        re.search(r"-\s+\*\*降级\*\*[:：][^\n]*转载", must_sec)
    )

    # 3. 必读=0 须写原因
    has_zero_reason = bool(
        re.search(r"今日无必读\s*[：:（(]\s*[^）)\n。]{2,}", md_text)
    )

    # 4. 全文 `- **降级**：` 枚举合法性
    valid_prefixes = _valid_demoted_prefixes()
    all_demotions = re.findall(
        r"^\s*-\s+\*\*降级\*\*[:：]\s*(.+?)\s*$", md_text, flags=re.MULTILINE
    )
    invalid_demotions: list[str] = []
    for raw_reason in all_demotions:
        # 支持多原因用 ；/; 分隔
        parts = [p.strip() for p in re.split(r"[；;]", raw_reason) if p.strip()]
        if not parts:
            invalid_demotions.append(raw_reason)
            continue
        for part in parts:
            if not any(part.startswith(pfx) for pfx in valid_prefixes):
                invalid_demotions.append(part)

    issues: list[str] = []
    if table_count is None:
        issues.append("优先级表缺少「🔴 必读」行")
    elif table_count != actual_count:
        issues.append(f"必读表数({table_count}) ≠ 实际篇数({actual_count})")
    if (
        table_count == 0 or (table_count is None and actual_count == 0)
    ) and not has_zero_reason:
        issues.append("必读为 0 但未说明原因（缺少「今日无必读：…」）")
    if must_has_reprint_demote:
        issues.append("必读段出现「降级：转载」文章")
    if dup_authors:
        issues.append(f"必读段同作者超过 1 篇: {dup_authors}")
    if invalid_demotions:
        issues.append(f"非法降级理由: {invalid_demotions}")

    metrics = {
        "must_read_table": table_count,
        "must_read_actual": actual_count,
        "has_zero_reason": has_zero_reason,
        "duplicate_must_read_authors": dup_authors,
        "must_has_reprint_demote": must_has_reprint_demote,
        "demotion_count": len(all_demotions),
        "invalid_demotions": invalid_demotions,
    }
    if issues:
        return False, "；".join(issues), metrics
    return (
        True,
        f"必读 {actual_count} 篇（表数一致，无同作者超限，降级理由 {len(all_demotions)} 条全合法）",
        metrics,
    )


def run_quality_checks(
    date_str: str,
    *,
    report_dir: Path | None = None,
    crawl_stats_path: Path | None = None,
    run_meta_path: Path | None = None,
    quality_log_path: Path | None = None,
    write_log: bool = True,
) -> dict[str, Any]:
    """执行 V2.0 4 项质量检查（Q1–Q4），可选追加一行到 quality_log.jsonl。"""
    base_dir = report_dir or DAILY
    is_shadow_dir = base_dir.resolve() != DAILY.resolve()
    report_path = base_dir / f"{date_str}.md"
    sidecar = _load_json_safe(base_dir / f"{date_str}.json")

    if run_meta_path is not None:
        run_meta = _load_json_safe(run_meta_path)
    elif not is_shadow_dir:
        run_meta = _load_json_safe(RUN_META)
    else:
        run_meta = None

    crawl_stats = _load_json_safe(crawl_stats_path or CRAWL_STATS)
    md_text = report_path.read_text(encoding="utf-8") if report_path.exists() else ""

    q1_ok, q1_detail, q1_m = check_quality_sla(
        date_str,
        report_path,
        sidecar=sidecar,
        run_meta=run_meta,
        is_shadow_dir=is_shadow_dir,
    )
    if not report_path.exists():
        checks = [
            {"id": "Q1", "name": "SLA", "ok": q1_ok, "detail": q1_detail},
            {"id": "Q2", "name": "覆盖", "ok": False, "detail": "日报文件不存在"},
            {"id": "Q3", "name": "可读性", "ok": False, "detail": "日报文件不存在"},
            {"id": "Q4", "name": "必读", "ok": False, "detail": "日报文件不存在"},
        ]
        merged_metrics: dict[str, Any] = dict(q1_m)
    else:
        q2_ok, q2_detail, q2_m = check_quality_coverage(
            date_str, md_text, sidecar=sidecar, crawl_stats=crawl_stats
        )
        q3_ok, q3_detail, q3_m = check_quality_readability(md_text)
        q4_ok, q4_detail, q4_m = check_quality_must_read(md_text)
        checks = [
            {"id": "Q1", "name": "SLA", "ok": q1_ok, "detail": q1_detail},
            {"id": "Q2", "name": "覆盖", "ok": q2_ok, "detail": q2_detail},
            {"id": "Q3", "name": "可读性", "ok": q3_ok, "detail": q3_detail},
            {"id": "Q4", "name": "必读", "ok": q4_ok, "detail": q4_detail},
        ]
        merged_metrics = {**q1_m, **q2_m, **q3_m, **q4_m}

    all_ok = all(c["ok"] for c in checks)
    report = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "date": date_str,
        "report_dir": str(base_dir),
        "ok": all_ok,
        "checks": checks,
        "metrics": merged_metrics,
    }

    if write_log:
        target_log = quality_log_path or QUALITY_LOG
        target_log.parent.mkdir(parents=True, exist_ok=True)
        with target_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(report, ensure_ascii=False) + "\n")

    return report


def main(argv: list[str] | None = None):
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    ap.add_argument(
        "--quality",
        action="store_true",
        help="执行 V2.0 质量线 4 检（Q1 SLA / Q2 覆盖 / Q3 可读性 / Q4 必读）",
    )
    ap.add_argument(
        "--report-dir",
        default=None,
        help="日报目录（仅 --quality 使用，默认 data/daily_reports）",
    )
    ap.add_argument(
        "--no-log",
        action="store_true",
        help="不写入 data/quality_log.jsonl（仅 --quality 使用）",
    )
    ap.add_argument(
        "--quality-log",
        default=None,
        help="自定义质量日志路径（仅 --quality 使用）",
    )
    ap.add_argument(
        "--run-meta",
        default=None,
        help="自定义 .last_run_meta.json 路径（仅 --quality 使用）",
    )
    a = ap.parse_args(argv)

    now = datetime.now()
    date_str = a.date or now.strftime("%Y-%m-%d")
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        print(f"日期格式不对: {date_str}", file=sys.stderr)
        return 2

    if a.quality:
        qres = run_quality_checks(
            date_str,
            report_dir=Path(a.report_dir) if a.report_dir else None,
            run_meta_path=Path(a.run_meta) if a.run_meta else None,
            quality_log_path=Path(a.quality_log) if a.quality_log else None,
            write_log=not a.no_log,
        )
        if a.json:
            print(json.dumps(qres, ensure_ascii=False, indent=1))
        else:
            print(f"价值投资日报质量检查（V2.0） — {date_str}")
            for chk in qres["checks"]:
                mark = "✅" if chk["ok"] else "⚠️"
                print(f"  {mark} {chk['id']} {chk['name']}: {chk['detail']}")
            print("  结论: " + ("全绿" if qres["ok"] else "存在质量告警"))
        return 0 if qres["ok"] else 3

    # 还没到产出时刻：整轮不判，退出 0。不要在这里制造「今天没有产物」的结论——
    # 那时候它本来就该没有（详见 before_due 的说明）。
    if before_due(date_str, now):
        if a.json:
            print(
                json.dumps(
                    {
                        "date": date_str,
                        "healthy": True,
                        "pending": True,
                        "reason": f"未到产出时刻（{PUBLISH_HOUR:02d}:00 + {GRACE_MIN} 分钟宽限）",
                    },
                    ensure_ascii=False,
                    indent=1,
                )
            )
        else:
            print(f"价值投资日报健康检查 — {date_str}")
            print(
                f"  ⏳ 未到产出时刻（{PUBLISH_HOUR:02d}:00 + {GRACE_MIN} 分钟宽限），本轮不判"
            )
            print("  结论: 待产出")
        return 0

    # 流水线刚跑完的那一段时间里，同步可能还没结束——按「进行中」处理，不误报。
    # 只对「今天」生效：查历史日期时不该有宽限。
    settle_after = None
    if date_str == now.strftime("%Y-%m-%d"):
        rp = DAILY / f"{date_str}.md"
        if rp.exists():
            candidate = datetime.fromtimestamp(rp.stat().st_mtime) + timedelta(
                minutes=GRACE_MIN
            )
            if now < candidate:  # 只有「刚跑完」才宽限，老产物不宽限
                settle_after = candidate

    results = [
        ("日报产物", *check_report(date_str, now)),
        ("笔记链接", *check_note(date_str)),
        ("原文入库", *check_uploads(date_str, settle_after=settle_after)),
    ]
    healthy = all(ok for _, ok, _ in results)

    if a.json:
        print(
            json.dumps(
                {
                    "date": date_str,
                    "healthy": healthy,
                    "checks": [
                        {"name": n, "ok": o, "detail": d} for n, o, d in results
                    ],
                },
                ensure_ascii=False,
                indent=1,
            )
        )
    else:
        print(f"价值投资日报健康检查 — {date_str}")
        for name, ok, detail in results:
            print(f"  {'✅' if ok else '❌'} {name}: {detail}")
        print("  结论: " + ("健康" if healthy else "不健康"))
    return 0 if healthy else 3


if __name__ == "__main__":
    sys.exit(main())
