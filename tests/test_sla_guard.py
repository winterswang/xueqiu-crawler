"""T3-4 单测：16K 长文截断检测与标注 + SLA 时间守卫并发循环。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta

from scripts.sla_guard import (
    DEFAULT_MAX_CONTENT_CHARS,
    SlaDeadlineGuard,
    detect_content_truncation,
    format_truncation_notice,
    make_timeout_result,
)


def test_detect_content_truncation_16k_boundary():
    # 12-25 量子科技长文 ~20,374 字 → 超过 16K 触发截断
    long_body = "字" * 20374
    info = detect_content_truncation(long_body)
    assert info == {
        "truncated": True,
        "content_chars": 20374,
        "analyzed_content_chars": 16000,
        "truncated_limit": 16000,
    }
    assert (
        format_truncation_notice(info["content_chars"], info["truncated_limit"])
        == "原文 20,374 字，分析基于前 16,000 字"
    )

    # 林奇长文 ~14,397 字 → 16K 下不再截断
    medium_body = "字" * 14397
    info_ok = detect_content_truncation(medium_body)
    assert info_ok == {
        "truncated": False,
        "content_chars": 14397,
        "analyzed_content_chars": 14397,
        "truncated_limit": DEFAULT_MAX_CONTENT_CHARS,
    }

    # 精确边界 16,000 不截断
    exact = detect_content_truncation("字" * 16000)
    assert exact["truncated"] is False


def test_make_timeout_result_uses_frozen_enum():
    res = make_timeout_result(
        {
            "article_id": "422186884",
            "user_id": "6249637706",
            "title": "SpaceX 算力豪赌",
            "author": "海豚研究君",
            "publish_time": "昨天 15:50",
            "publish_ts": "2026-12-24T15:50:00",
        }
    )
    assert res["priority"] == "reference"
    assert res["demoted_reason"] == "analysis_timeout"
    assert res["quality_passed"] is False
    assert res["timed_out"] is True
    assert res["article_id"] == "422186884"


def test_sla_guard_wall_clock_morning_window_and_sla_ok():
    start = datetime(2026, 12, 26, 8, 10, 0)
    guard = SlaDeadlineGuard(start_time=start, now_fn=lambda: start)
    assert guard.active is True
    assert guard.is_analysis_expired(datetime(2026, 12, 26, 8, 16, 59)) is False
    assert guard.is_analysis_expired(datetime(2026, 12, 26, 8, 17, 0)) is True
    assert guard.is_report_deadline_reached(datetime(2026, 12, 26, 8, 19, 0)) is True
    assert guard.check_sla_ok(datetime(2026, 12, 26, 8, 19, 59)) is True
    assert guard.check_sla_ok(datetime(2026, 12, 26, 8, 20, 0)) is True
    assert guard.check_sla_ok(datetime(2026, 12, 26, 8, 20, 1)) is False


def test_sla_guard_afternoon_replay_does_not_false_expire_by_morning_clock():
    """晚间 22:00 影子回放/补跑不应被当日早班 08:17 墙钟误判超时。"""
    evening = datetime(2026, 12, 25, 22, 0, 0)
    guard = SlaDeadlineGuard(start_time=evening, now_fn=lambda: evening)
    assert guard.active is False
    assert guard.is_analysis_expired(evening) is False
    # 但 check_sla_ok 仍如实反映是否超过当日 08:20
    assert guard.check_sla_ok(evening) is False


def test_sla_guard_run_with_deadline_stops_on_timeout_and_demotes_unfinished():
    """到点停止等待：已完成的保留，未完成的降为 reference + analysis_timeout。"""
    articles = [
        {"article_id": "fast-1", "title": "快文章1"},
        {"article_id": "slow-2", "title": "慢文章2"},
        {"article_id": "fast-3", "title": "快文章3"},
    ]

    def worker(art: dict) -> dict:
        if art["article_id"] == "slow-2":
            time.sleep(1.5)
        else:
            time.sleep(0.02)
        return {
            "article_id": art["article_id"],
            "title": art["title"],
            "quality_passed": True,
            "priority": "must_read",
        }

    # 用真实的 wall clock 配合 0.25s 预算测试真实并发超时中断
    guard = SlaDeadlineGuard(max_runtime_seconds=0.25)
    t0 = time.monotonic()
    results, timeout_count = guard.run_with_deadline(articles, worker, max_workers=3)
    elapsed = time.monotonic() - t0

    assert elapsed < 1.0, f"超时守卫应在 deadline 处快速返回，实际耗时 {elapsed:.2f}s"
    assert len(results) == 3
    assert [r["article_id"] for r in results] == ["fast-1", "slow-2", "fast-3"]
    assert results[0]["priority"] == "must_read"
    assert results[2]["priority"] == "must_read"
    assert results[1]["priority"] == "reference"
    assert results[1]["demoted_reason"] == "analysis_timeout"
    assert timeout_count == 1


def test_sla_guard_already_expired_immediately_demotes_all():
    start = datetime(2026, 12, 26, 8, 17, 5)
    guard = SlaDeadlineGuard(
        start_time=start,
        enforce_past_deadline=True,
        now_fn=lambda: start + timedelta(seconds=1),
    )
    called = []
    articles = [{"article_id": "1", "title": "A"}, {"article_id": "2", "title": "B"}]
    results, timeout_count = guard.run_with_deadline(
        articles, lambda a: called.append(a) or {}, max_workers=2
    )
    assert called == []
    assert timeout_count == 2
    assert all(r["demoted_reason"] == "analysis_timeout" for r in results)
