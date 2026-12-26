#!/usr/bin/env python3
"""价值投资日报 V2.0 生成入口（T2-5）.

特性：
- 读入指定日期文章（索引优先 + 文件系统兜底），接入 T1-1 真标题清洗、T1-4 发布时间解析、T3-4 16K 截断检测；
- 并发 4（可配）+ `SlaDeadlineGuard` 时间守卫（默认 08:17 截止分析，08:19 前必落盘，超时篇降级为 `analysis_timeout`）；
- 完整串联 W-A（`select_articles_v2` → `apply_dedupe_rules`）→ W-B（`render_report_v2`）→ W-D（`write_report_html`）；
- 原子落盘 `{date}.md`、`{date}.json`、`{date}.html`（受 `REPORT_V2_HTML` 控制，失败不阻断）与 `.last_run_meta.json`；
- 影子模式（`--shadow` 或 `REPORT_V2_SHADOW=1`）严格隔离到 `data/daily_reports_v2/`，绝不覆盖生产日报与生产 `.last_run_meta.json`；
- 不修改 V1 `generate_report.py`，保持 1 行 `.env` 可回退。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent

_dotenv_path = PROJECT_ROOT / ".env"
if _dotenv_path.exists():
    load_dotenv(_dotenv_path, override=False)

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from analyzer import ArticleAnalyzer  # noqa: E402
from generate_report import _extract_article_body  # noqa: E402
from llm_config import load_config  # noqa: E402
from logging_utils import get_logger, log_execution_summary  # noqa: E402
from report_v2 import crossday  # noqa: E402
from report_v2.dedupe import apply_dedupe_rules  # noqa: E402
from report_v2.render_md import load_accounts_summary, render_report_v2  # noqa: E402
from report_v2.schema import load_report_v2_config  # noqa: E402
from report_v2.select import select_articles_v2  # noqa: E402
from sla_guard import (  # noqa: E402
    DEFAULT_ANALYSIS_DEADLINE,
    DEFAULT_MAX_CONTENT_CHARS,
    DEFAULT_SLA_DEADLINE,
    SlaDeadlineGuard,
    detect_content_truncation,
    make_timeout_result,
)
from time_utils import parse_relative_time  # noqa: E402
from title_guard import extract_body_h1, is_usable_title, resolve_title  # noqa: E402
from waf_bridge import is_error_page  # noqa: E402

TOKEN_BUDGET_WARN_THRESHOLD = 70000
_NON_USER_DIRS = frozenset(
    {"daily_reports", "daily_reports_v2", "history", "state", "__pycache__"}
)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _merge_json_file(path: Path, payload: dict[str, Any]) -> None:
    existing: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError):
            existing = {}
    existing.update(payload)
    _atomic_write_text(path, json.dumps(existing, ensure_ascii=False, indent=2) + "\n")


def _parse_iso_dt(value: str | None, fallback: datetime) -> datetime:
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(
            tzinfo=None
        )
    except ValueError:
        return fallback


def _enrich_article(
    raw: dict[str, Any],
    *,
    max_content_chars: int,
    fallback_dt: datetime,
) -> dict[str, Any] | None:
    """用 T1-1 / T1-4 / T3-4 工具清洗单篇输入，过滤错误页与不可用标题."""
    body = raw.get("content", "") or ""
    raw_title = str(raw.get("title") or "")
    body_h1 = extract_body_h1(body)
    resolved_title = resolve_title(raw_title, "", body_h1)
    if not is_usable_title(resolved_title):
        return None
    if is_error_page(resolved_title, body):
        return None

    uid = str(raw.get("user_id") or raw.get("uid") or "").strip()
    article_id = str(raw.get("article_id") or "").strip()
    crawl_time_str = str(raw.get("crawl_time") or "")
    crawl_dt = _parse_iso_dt(crawl_time_str, fallback_dt)

    publish_time_raw = str(raw.get("publish_time") or "").strip()
    publish_ts = raw.get("publish_ts")
    if not publish_ts and publish_time_raw:
        publish_ts = parse_relative_time(publish_time_raw, now=crawl_dt)

    trunc = detect_content_truncation(body, max_content_chars=max_content_chars)
    url = raw.get("url") or (
        f"https://xueqiu.com/{uid}/{article_id}" if uid and article_id else ""
    )

    return {
        "article_id": article_id,
        "user_id": uid,
        "uid": uid,
        "title": resolved_title,
        "raw_title": raw_title,
        "author": str(raw.get("author") or "未知").strip(),
        "url": url,
        "publish_time": publish_time_raw,
        "publish_time_raw": publish_time_raw,
        "publish_ts": publish_ts,
        "crawl_time": crawl_time_str,
        "content": body,
        "content_chars": trunc["content_chars"],
        "word_count": trunc["content_chars"],
        "truncated": trunc["truncated"],
        "truncated_limit": trunc["truncated_limit"],
        "truncated_at": trunc["truncated_limit"] if trunc["truncated"] else None,
        "content_source": str(raw.get("content_source") or "full"),
        "filepath": raw.get("filepath", ""),
    }


def get_articles_for_date(
    data_dir: str | Path = "data",
    *,
    date: str | None = None,
    max_content_chars: int = DEFAULT_MAX_CONTENT_CHARS,
) -> list[dict[str, Any]]:
    """读取指定日期文章（索引优先 + 文件系统兜底），自动清洗真标题/发布时间/截断信息."""
    data_path = Path(data_dir)
    target_date = date or datetime.now().strftime("%Y-%m-%d")
    fallback_dt = _parse_iso_dt(f"{target_date}T08:05:00", datetime.now())
    index_file = data_path / "index.json"

    indexed_ids: set[str] = set()
    raw_articles: list[dict[str, Any]] = []

    if index_file.exists():
        try:
            index = json.loads(index_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            index = {"articles": {}}

        for index_key, info in (index.get("articles") or {}).items():
            crawl_time = str(info.get("crawl_time") or "")
            if not crawl_time.startswith(target_date):
                continue
            article_id = str(info.get("article_id") or index_key)
            uid = str(info.get("user_id") or "")
            indexed_ids.add(article_id)

            filepath = info.get("filepath") or info.get("file_path") or ""
            file_obj = (
                Path(filepath) if filepath else (data_path / uid / f"{article_id}.md")
            )
            if not file_obj.exists():
                # 兜底按相对 data_path 查找（兼容跨目录测试）
                alt = data_path / uid / f"{article_id}.md"
                if alt.exists():
                    file_obj = alt
                else:
                    continue
            try:
                raw_md = file_obj.read_text(encoding="utf-8")
            except OSError:
                continue

            raw_articles.append(
                {
                    "article_id": article_id,
                    "user_id": uid,
                    "title": info.get("title", ""),
                    "author": info.get("author", ""),
                    "publish_time": info.get("publish_time", ""),
                    "publish_ts": info.get("publish_ts"),
                    "crawl_time": crawl_time,
                    "content": _extract_article_body(raw_md),
                    "content_source": info.get("content_source", "full"),
                    "filepath": str(file_obj),
                }
            )

    # 文件系统兜底（仅扫描目标日期 mtime 的 .md）
    if data_path.exists():
        for user_dir in sorted(data_path.iterdir()):
            if not user_dir.is_dir() or user_dir.name in _NON_USER_DIRS:
                continue
            for md_file in sorted(user_dir.glob("*.md")):
                article_id = md_file.stem
                if article_id in indexed_ids:
                    continue
                try:
                    mtime = datetime.fromtimestamp(md_file.stat().st_mtime)
                except OSError:
                    continue
                if mtime.strftime("%Y-%m-%d") != target_date:
                    continue
                try:
                    raw_md = md_file.read_text(encoding="utf-8")
                except OSError:
                    continue
                title = ""
                author = ""
                publish_time = ""
                for line in raw_md.splitlines():
                    if line.startswith("# ") and not title:
                        title = line[2:].strip()
                    if "作者：" in line and not author:
                        author = (
                            line.split("作者：")[-1]
                            .split("|")[0]
                            .split("｜")[0]
                            .strip()
                        )
                    if "发布时间：" in line and not publish_time:
                        publish_time = (
                            line.split("发布时间：")[-1]
                            .split("|")[0]
                            .split("｜")[0]
                            .strip()
                        )
                raw_articles.append(
                    {
                        "article_id": article_id,
                        "user_id": user_dir.name,
                        "title": title,
                        "author": author,
                        "publish_time": publish_time,
                        "crawl_time": mtime.isoformat(),
                        "content": _extract_article_body(raw_md),
                        "filepath": str(md_file),
                    }
                )

    enriched: list[dict[str, Any]] = []
    for raw in raw_articles:
        item = _enrich_article(
            raw, max_content_chars=max_content_chars, fallback_dt=fallback_dt
        )
        if item is not None:
            enriched.append(item)
    return enriched


def _load_crawl_stats(data_dir: Path) -> dict[str, Any] | None:
    stats_file = data_dir / ".last_crawl_stats.json"
    if not stats_file.exists():
        return None
    try:
        loaded = json.loads(stats_file.read_text(encoding="utf-8"))
        return loaded if isinstance(loaded, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _load_skip_reasons(data_dir: Path, target_date: str) -> dict[str, int]:
    """从 data/skip_cache.json 汇总当日丢弃原因计数（只读，不存在返回空 dict）."""
    cache_file = data_dir / "skip_cache.json"
    if not cache_file.exists():
        return {}
    try:
        loaded = json.loads(cache_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    entries = loaded.get("entries") if isinstance(loaded, dict) else None
    if not isinstance(entries, dict):
        entries = loaded if isinstance(loaded, dict) else {}
    counts: dict[str, int] = {}
    for entry in entries.values():
        if not isinstance(entry, dict):
            continue
        ts = str(
            entry.get("skipped_at")
            or entry.get("updated_at")
            or entry.get("date")
            or ""
        )
        if ts and not ts.startswith(target_date):
            continue
        reason = str(entry.get("skip_reason") or entry.get("reason") or "").strip()
        if reason:
            counts[reason] = counts.get(reason, 0) + 1
    return counts


def _maybe_write_html(
    md_text: str,
    html_path: Path,
    *,
    date: str,
    meta: dict[str, Any],
    enable_html: bool,
    logger: Any,
) -> tuple[bool, str]:
    """按开关生成单文件 HTML，异常时优雅降级返回 html_ok=False，绝不阻断主流程."""
    if not enable_html:
        return False, ""
    try:
        from report_v2.render_html import (  # noqa: E402
            is_html_export_enabled,
            render_report_html_from_md,
        )

        if not is_html_export_enabled():
            return False, ""
        html_text = render_report_html_from_md(md_text, date=date, meta=meta)
        _atomic_write_text(html_path, html_text)
        return True, str(html_path)
    except Exception as exc:  # noqa: BLE001
        logger.warning("HTML 渲染失败（已降级跳过，不阻断主报告）: %s", exc)
        return False, ""


def generate_today_report_v2(
    *,
    data_dir: str | Path = "data",
    date: str | None = None,
    output_path: str | Path | None = None,
    shadow: bool | None = None,
    shadow_dir: str | Path | None = None,
    api_key: str | None = None,
    limit: int = 50,
    concurrency: int = 4,
    deadline_time: str | None = DEFAULT_ANALYSIS_DEADLINE,
    max_runtime_seconds: float | None = None,
    crawl_seconds: float = 0.0,
    enable_html: bool = True,
    accounts_config: str | Path | None = None,
    analyzer: Any | None = None,
    force_overwrite: bool = False,
) -> dict[str, Any]:
    """V2.0 日报生成主流程（可 import 调用 & 单测）.

    Returns:
        dict: {md_path, json_path, html_path, run_meta_path, report_md, report_json, run_meta}
    """
    logger = get_logger()
    started_dt = datetime.now()
    t_start = time.monotonic()

    data_path = Path(data_dir)
    target_date = date or started_dt.strftime("%Y-%m-%d")

    if shadow is None:
        shadow = os.environ.get("REPORT_V2_SHADOW", "0").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )

    # 输出目录与 run_meta 路径（影子模式严格隔离！）
    if output_path:
        md_path = Path(output_path)
        out_dir = md_path.parent
    elif shadow:
        out_dir = Path(shadow_dir) if shadow_dir else (data_path / "daily_reports_v2")
        md_path = out_dir / f"{target_date}.md"
    else:
        out_dir = data_path / "daily_reports"
        md_path = out_dir / f"{target_date}.md"

    json_path = md_path.with_suffix(".json")
    html_path = md_path.with_suffix(".html")
    card_json_path = md_path.with_suffix(".card.json")
    run_meta_path = (
        out_dir / ".last_run_meta.json" if shadow else data_path / ".last_run_meta.json"
    )

    # 加载配置（读取 max_content_chars，默认 16000）
    cfg_file = PROJECT_ROOT / "config" / "config.yaml"
    cfg = (
        yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        if cfg_file.exists()
        else load_config()
    ) or {}
    max_content_chars = int(
        (cfg.get("analysis") or {}).get("max_content_chars", DEFAULT_MAX_CONTENT_CHARS)
    )

    logger.info("=" * 50)
    logger.info(
        "开始生成 V2 日报: date=%s, shadow=%s, concurrency=%d, max_chars=%d",
        target_date,
        shadow,
        concurrency,
        max_content_chars,
    )

    articles = get_articles_for_date(
        data_path, date=target_date, max_content_chars=max_content_chars
    )

    # C-1 0 新增不覆盖已有非空好日报保护（与 V1 保持一致）
    if (
        not articles
        and not force_overwrite
        and md_path.exists()
        and md_path.stat().st_size > 0
    ):
        kept_md = md_path.read_text(encoding="utf-8")
        kept_json = {}
        if json_path.exists():
            try:
                kept_json = json.loads(json_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                kept_json = {}
        logger.info(
            "今日已有 V2 日报 (%s, %d B)，0 新增时不覆盖",
            md_path.name,
            md_path.stat().st_size,
        )
        return {
            "md_path": str(md_path),
            "json_path": str(json_path),
            "html_path": str(html_path) if html_path.exists() else "",
            "run_meta_path": str(run_meta_path),
            "report_md": kept_md,
            "report_json": kept_json,
            "run_meta": {},
            "preserved_existing": True,
        }

    if len(articles) > limit:
        logger.info("限制分析前 %d 篇（共 %d 篇）", limit, len(articles))
        articles = articles[:limit]

    crawl_stats = _load_crawl_stats(data_path)
    accounts_info = load_accounts_summary(accounts_config)
    skip_reasons = _load_skip_reasons(data_path, target_date)

    # 初始化分析器（0 篇时不实例化，避免无谓初始化开销）
    analysis_t0 = time.monotonic()
    guard = SlaDeadlineGuard(
        analysis_deadline=deadline_time,
        sla_deadline=DEFAULT_SLA_DEADLINE,
        max_runtime_seconds=max_runtime_seconds,
        start_time=started_dt,
    )

    results: list[dict[str, Any]] = []
    timed_out_count = 0
    analyzer_stats: dict[str, Any] = {}
    model_name = (
        (cfg.get("analysis") or {})
        .get("models", {})
        .get(
            (cfg.get("analysis") or {}).get("provider", "minimax"),
            "deepseek-v4-1-flash-260910",
        )
    )

    if articles:
        active_analyzer = analyzer or ArticleAnalyzer(api_key=api_key, config=cfg)
        model_name = getattr(active_analyzer, "model_name", model_name) or model_name
        stats_lock = threading.Lock()

        def _analyze_worker(art: dict[str, Any]) -> dict[str, Any]:
            try:
                res = active_analyzer.analyze_article(art)
                if not isinstance(res, dict):
                    raise TypeError("analyze_article must return dict")
                # 补齐失败降级枚举
                if res.get("analysis") is None and res.get("quality_passed"):
                    res.setdefault("demoted_reason", "llm_failed")
                return res
            except Exception as exc:  # noqa: BLE001
                with stats_lock:
                    logger.warning(
                        "单篇分析异常（已降级为 llm_failed）%s: %s",
                        art.get("title", "")[:40],
                        exc,
                    )
                return {
                    "quality_passed": False,
                    "priority": "reference",
                    "demoted_reason": "llm_failed",
                    "issues": [f"分析异常: {exc}"],
                    "analysis": None,
                    "scores": {"total": 0},
                }

        results, timed_out_count = guard.run_with_deadline(
            articles,
            _analyze_worker,
            max_workers=max(1, int(concurrency)),
            on_timeout=make_timeout_result,
        )
        if hasattr(active_analyzer, "get_stats"):
            analyzer_stats = dict(active_analyzer.get_stats() or {})

    analysis_seconds = round(time.monotonic() - analysis_t0, 2)

    # 选文 → 去重 → 渲染
    selected_items = select_articles_v2(articles, results)
    cleaned_items, event_groups, dedupe_hits = apply_dedupe_rules(
        selected_items, return_hits=True
    )

    # V2.1 D 跨日主线轻量：渲染前读近 7 日历史，给必读/值得关注打「续」标记（零 LLM）
    crossday_cfg = load_report_v2_config().get("crossday", {}) or {}
    if crossday_cfg.get("enabled", True):
        try:
            crossday_history = crossday.load_history(
                out_dir,
                target_date,
                days=int(crossday_cfg.get("history_days", 7) or 7),
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("跨日主线历史加载失败（已降级为 0 标记，不阻断）: %s", exc)
            crossday_history = None
        if crossday_history is not None:
            for item in cleaned_items:
                if item.priority in ("must_read", "worth_reading"):
                    item.continuation = crossday_history.find(
                        item.event_key, list(item.stocks or [])
                    )

    finished_dt = datetime.now()
    md_text, report_json = render_report_v2(
        cleaned_items,
        date=target_date,
        model_name=model_name,
        crawl_stats=crawl_stats,
        accounts_info=accounts_info,
        event_groups=event_groups,
        dedupe_hits=dedupe_hits,
        llm_stats=analyzer_stats,
        analysis_seconds=analysis_seconds,
        data_cutoff=finished_dt.strftime("%H:%M"),
        generated_at=finished_dt,
        shadow=shadow,
    )

    # 原子落盘 md 与 json
    _atomic_write_text(md_path, md_text)
    _atomic_write_text(
        json_path, json.dumps(report_json, ensure_ascii=False, indent=2) + "\n"
    )

    # HTML 加强版生成（失败不阻断）
    html_ok, written_html_path = _maybe_write_html(
        md_text,
        html_path,
        date=target_date,
        meta=report_json,
        enable_html=enable_html,
        logger=logger,
    )

    done_dt = datetime.now()
    total_seconds = round(float(crawl_seconds) + (time.monotonic() - t_start), 2)
    # 影子离线回放（启动时刻已过当日 08:20）按 20 分钟总预算判 sla_ok，早班严格按 08:20 墙钟判
    if (
        shadow
        and guard.sla_deadline_dt is not None
        and started_dt > guard.sla_deadline_dt
    ):
        sla_ok = timed_out_count == 0 and total_seconds <= 20 * 60
    else:
        sla_ok = guard.check_sla_ok(done_dt)

    metrics = report_json.get("metrics") or {}
    counts = report_json.get("counts") or {}
    tokens_in = int(metrics.get("tokens_in", 0) or 0)
    tokens_out = int(metrics.get("tokens_out", 0) or 0)
    tokens_total = tokens_in + tokens_out
    token_budget_warn = tokens_total >= TOKEN_BUDGET_WARN_THRESHOLD
    if token_budget_warn:
        logger.warning(
            "⚠️ 今日 token 消耗 %d 已达到/超过告警线 %d",
            tokens_total,
            TOKEN_BUDGET_WARN_THRESHOLD,
        )

    run_meta: dict[str, Any] = {
        "date": target_date,
        "report_version": "v2",
        "shadow": bool(shadow),
        "started_at": started_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "finished_at": done_dt.strftime("%Y-%m-%dT%H:%M:%S"),
        "md_path": str(md_path),
        "json_path": str(json_path),
        "html_path": written_html_path,
        "card_json_path": str(card_json_path) if not shadow else "",
        "crawl_seconds": round(float(crawl_seconds), 2),
        "analysis_seconds": analysis_seconds,
        "total_seconds": total_seconds,
        "sla_deadline": DEFAULT_SLA_DEADLINE,
        "sla_ok": bool(sla_ok),
        "analysis_timed_out_count": int(timed_out_count),
        "concurrency": int(concurrency),
        "model_name": model_name,
        "llm_calls": int(metrics.get("llm_calls", 0) or 0),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "tokens_total": tokens_total,
        "token_budget_warn": token_budget_warn,
        "must_read": int(counts.get("must_read", 0) or 0),
        "worth_reading": int(counts.get("worth_reading", 0) or 0),
        "reference": int(counts.get("reference", 0) or 0),
        "truncated_articles": int(metrics.get("truncated_articles", 0) or 0),
        "html_ok": bool(html_ok),
        "hot_mode": "",
        "skip_reasons": skip_reasons,
    }
    _merge_json_file(run_meta_path, run_meta)

    log_execution_summary(
        {
            "report_version": "v2",
            "shadow": bool(shadow),
            "date": target_date,
            "total_articles": counts.get("total", 0),
            "passed_analysis": counts.get("passed", 0),
            "must_read": counts.get("must_read", 0),
            "worth_reading": counts.get("worth_reading", 0),
            "reference": counts.get("reference", 0),
            "analysis_timed_out": timed_out_count,
            "llm_calls": run_meta["llm_calls"],
            "tokens_total": tokens_total,
            "analysis_seconds": analysis_seconds,
            "sla_ok": sla_ok,
            "html_ok": html_ok,
            "output_path": str(md_path),
        }
    )
    logger.info(
        "V2 报告生成完成: %s (shadow=%s, 必读=%d, 值得关注=%d, 参考=%d, 超时=%d, token=%d, 耗时=%.1fs, html=%s)",
        md_path,
        shadow,
        run_meta["must_read"],
        run_meta["worth_reading"],
        run_meta["reference"],
        timed_out_count,
        tokens_total,
        analysis_seconds,
        html_ok,
    )

    return {
        "md_path": str(md_path),
        "json_path": str(json_path),
        "html_path": written_html_path,
        "run_meta_path": str(run_meta_path),
        "report_md": md_text,
        "report_json": report_json,
        "run_meta": run_meta,
        "preserved_existing": False,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="生成价值投资日报 V2.0（含影子与并发支持）"
    )
    parser.add_argument("--data-dir", default="data", help="数据目录（默认 data）")
    parser.add_argument("--date", default=None, help="目标日期 YYYY-MM-DD（默认今日）")
    parser.add_argument("--output", default=None, help="显式指定 Markdown 输出路径")
    parser.add_argument(
        "--shadow",
        action="store_true",
        help="影子模式：仅写 data/daily_reports_v2/ 与影子 run_meta，不碰生产目录",
    )
    parser.add_argument(
        "--shadow-dir",
        default=None,
        help="自定义影子输出目录（隐含 --shadow）",
    )
    parser.add_argument("--api-key", default=None, help="可选 API Key")
    parser.add_argument(
        "--limit", type=int, default=50, help="最大分析文章数（默认 50）"
    )
    parser.add_argument(
        "--concurrency", type=int, default=4, help="LLM 并发度（默认 4）"
    )
    parser.add_argument(
        "--deadline-time",
        default=DEFAULT_ANALYSIS_DEADLINE,
        help="SLA 分析截止时刻 HH:MM 或 off（默认 08:17）",
    )
    parser.add_argument(
        "--max-runtime-seconds",
        type=float,
        default=None,
        help="可选分析阶段最大墙钟秒数（测试或强制上限用）",
    )
    parser.add_argument(
        "--crawl-seconds",
        type=float,
        default=0.0,
        help="本轮爬取耗时秒数（由 run_daily.sh 传入写入 run_meta）",
    )
    parser.add_argument(
        "--accounts-config",
        default=None,
        help="账号配置文件路径（默认 config/accounts.yaml）",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="跳过单文件 HTML 生成",
    )
    parser.add_argument(
        "--force-overwrite",
        action="store_true",
        help="即使 0 新增也覆盖已有文件（默认不覆盖非空好日报）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    shadow = True if (args.shadow or args.shadow_dir) else None
    generate_today_report_v2(
        data_dir=args.data_dir,
        date=args.date,
        output_path=args.output,
        shadow=shadow,
        shadow_dir=args.shadow_dir,
        api_key=args.api_key,
        limit=args.limit,
        concurrency=args.concurrency,
        deadline_time=args.deadline_time,
        max_runtime_seconds=args.max_runtime_seconds,
        crawl_seconds=args.crawl_seconds,
        enable_html=not args.no_html,
        accounts_config=args.accounts_config,
        force_overwrite=args.force_overwrite,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
