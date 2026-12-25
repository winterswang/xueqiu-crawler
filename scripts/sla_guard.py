"""T3-4：SLA 时间守卫（08:17 分析截止 / 08:19 必写报告 / 08:20 SLA）与 16K 长文截断工具。

供 ``scripts/generate_report_v2.py`` 与 ``scripts/report_v2/render_md.py`` 直接调用，
遵循四方接口冻结定稿 v2.0 的字段与签名契约。
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

DEFAULT_MAX_CONTENT_CHARS = 16000
DEFAULT_ANALYSIS_DEADLINE = "08:17"
DEFAULT_REPORT_DEADLINE = "08:19"
DEFAULT_SLA_DEADLINE = "08:20"

_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?$")
_DISABLED_SPECS = frozenset({"off", "none", "disabled", "0"})


def parse_deadline(
    spec: str | None,
    *,
    default_hhmm: str,
    now: datetime,
) -> datetime | None:
    """将 ``HH:MM`` / ``HH:MM:SS`` / ISO 时间串解析为当日 ``datetime``。

    - ``spec is None``：采用 ``default_hhmm``；
    - ``spec`` 为空串或 ``off``/``none``/``disabled``/``0``：返回 ``None``（禁用该截止点）。
    """
    raw = default_hhmm if spec is None else spec.strip()
    if not raw or raw.lower() in _DISABLED_SPECS:
        return None

    ref = now.replace(microsecond=0, tzinfo=None)
    m = _HHMM_RE.match(raw)
    if m:
        hh, mm, ss = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        return ref.replace(hour=hh, minute=mm, second=ss)

    try:
        dt = datetime.fromisoformat(raw)
        return dt.replace(microsecond=0, tzinfo=None)
    except ValueError:
        logger.warning("无法解析 SLA 时间配置 %r，回退默认 %s", raw, default_hhmm)
        m2 = _HHMM_RE.match(default_hhmm)
        assert m2 is not None
        return ref.replace(
            hour=int(m2.group(1)),
            minute=int(m2.group(2)),
            second=int(m2.group(3) or 0),
        )


def detect_content_truncation(
    body: str,
    max_content_chars: int = DEFAULT_MAX_CONTENT_CHARS,
) -> dict[str, Any]:
    """检测正文是否超过 LLM 字符上限，返回与 ArticleResultV2 对齐的冻结字典。"""
    text = body or ""
    content_chars = len(text)
    limit = max(1, int(max_content_chars))
    truncated = content_chars > limit
    return {
        "truncated": truncated,
        "content_chars": content_chars,
        "analyzed_content_chars": min(content_chars, limit),
        "truncated_limit": limit,
    }


def format_truncation_notice(
    content_chars: int,
    truncated_limit: int = DEFAULT_MAX_CONTENT_CHARS,
) -> str:
    """格式化超长文截断提示，供报告详情头部渲染。"""
    return f"原文 {int(content_chars):,} 字，分析基于前 {int(truncated_limit):,} 字"


def make_timeout_result(article: dict[str, Any]) -> dict[str, Any]:
    """构造 SLA 时间守卫触发时的统一超时降级结果（冻结枚举 analysis_timeout）。"""
    return {
        "article_id": str(article.get("article_id", "")),
        "user_id": str(article.get("user_id", "")),
        "title": str(article.get("title", "")),
        "author": str(article.get("author", "")),
        "publish_time": str(article.get("publish_time", "")),
        "publish_ts": article.get("publish_ts"),
        "quality_passed": False,
        "priority": "reference",
        "demoted_reason": "analysis_timeout",
        "issues": ["分析超时(SLA守卫)"],
        "analysis": None,
        "score": {"total": 0},
        "timed_out": True,
    }


class SlaDeadlineGuard:
    """每日日报 08:20 SLA 时间守卫。

    行为规则：
    1. 正常早班窗口（启动时刻早于 ``analysis_deadline``）启用墙钟截止守卫（默认 08:17）。
    2. 午后/晚间手动补跑或影子回放（启动时刻已晚于当日 ``08:17``）默认不因早班墙钟
       立刻超时，除非显式指定 ``max_runtime_seconds`` 或 ``enforce_past_deadline=True``。
    3. ``check_sla_ok(completed_at)`` 始终按真实墙钟对比 ``sla_deadline``（默认 08:20）。
    """

    def __init__(
        self,
        *,
        analysis_deadline: str | None = None,
        report_deadline: str | None = None,
        sla_deadline: str | None = None,
        max_runtime_seconds: float | None = None,
        enforce_past_deadline: bool = False,
        now_fn: Callable[[], datetime] = datetime.now,
        start_time: datetime | None = None,
    ) -> None:
        self._now_fn = now_fn
        self.start_time = (start_time or now_fn()).replace(microsecond=0, tzinfo=None)

        env_analysis = (
            os.environ.get("ANALYSIS_DEADLINE")
            if analysis_deadline is None
            else analysis_deadline
        )
        env_report = (
            os.environ.get("REPORT_DEADLINE")
            if report_deadline is None
            else report_deadline
        )
        env_sla = (
            os.environ.get("SLA_DEADLINE") if sla_deadline is None else sla_deadline
        )

        self.sla_deadline_dt = parse_deadline(
            env_sla, default_hhmm=DEFAULT_SLA_DEADLINE, now=self.start_time
        )
        self.report_deadline_dt = parse_deadline(
            env_report, default_hhmm=DEFAULT_REPORT_DEADLINE, now=self.start_time
        )

        if max_runtime_seconds is not None:
            self.analysis_deadline_dt: datetime | None = self.start_time + timedelta(
                seconds=max(0.0, float(max_runtime_seconds))
            )
            self._guard_active = True
        else:
            parsed_analysis = parse_deadline(
                env_analysis,
                default_hhmm=DEFAULT_ANALYSIS_DEADLINE,
                now=self.start_time,
            )
            self.analysis_deadline_dt = parsed_analysis
            if parsed_analysis is None:
                self._guard_active = False
            elif enforce_past_deadline:
                self._guard_active = True
            else:
                # 非早班补跑/影子回放（启动时刻已过当日 08:17）不误掐任务
                self._guard_active = self.start_time < parsed_analysis

    def _now(self, now: datetime | None = None) -> datetime:
        return (now or self._now_fn()).replace(microsecond=0, tzinfo=None)

    @property
    def active(self) -> bool:
        return self._guard_active and self.analysis_deadline_dt is not None

    def remaining_analysis_seconds(self, now: datetime | None = None) -> float | None:
        """距离分析截止的剩余秒数；未激活守卫时返回 ``None``。"""
        if not self.active or self.analysis_deadline_dt is None:
            return None
        delta = (self.analysis_deadline_dt - self._now(now)).total_seconds()
        return max(0.0, delta)

    def is_analysis_expired(self, now: datetime | None = None) -> bool:
        """是否已到达/超过分析截止时刻。"""
        if not self.active or self.analysis_deadline_dt is None:
            return False
        return self._now(now) >= self.analysis_deadline_dt

    # 便捷别名
    is_expired = is_analysis_expired

    def is_report_deadline_reached(self, now: datetime | None = None) -> bool:
        """是否已到达报告强制落盘时刻（默认 08:19）。"""
        if not self.active or self.report_deadline_dt is None:
            return False
        return self._now(now) >= self.report_deadline_dt

    def check_sla_ok(self, completed_at: datetime | None = None) -> bool:
        """判定落盘时刻是否满足 08:20 SLA（≤ sla_deadline 视为达标）。"""
        if self.sla_deadline_dt is None:
            return True
        return self._now(completed_at) <= self.sla_deadline_dt

    def run_with_deadline(
        self,
        items: Sequence[T],
        worker: Callable[[T], dict[str, Any]],
        *,
        max_workers: int = 4,
        on_timeout: Callable[[T], dict[str, Any]] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        """带 SLA 守卫的并发分析循环。

        - 按输入顺序返回结果列表与 ``timeout_count``；
        - 到达 ``analysis_deadline`` 时停止等待尚未完成的篇目，立即用
          ``on_timeout``（默认 ``make_timeout_result``）补齐并及时释放返回，
          保障 08:19 前写出部分报告。
        """
        if not items:
            return [], 0

        fallback_fn: Callable[[Any], dict[str, Any]] = (
            on_timeout if on_timeout is not None else make_timeout_result
        )
        results: list[dict[str, Any] | None] = [None] * len(items)
        timeout_count = 0

        if self.is_analysis_expired():
            for idx, item in enumerate(items):
                results[idx] = fallback_fn(item)
                timeout_count += 1
            return [r for r in results if r is not None], timeout_count

        pool = ThreadPoolExecutor(max_workers=max(1, int(max_workers)))
        future_to_idx: dict[Future[dict[str, Any]], int] = {}
        try:
            for idx, item in enumerate(items):
                if self.is_analysis_expired():
                    results[idx] = fallback_fn(item)
                    timeout_count += 1
                    continue
                fut = pool.submit(worker, item)
                future_to_idx[fut] = idx

            pending = set(future_to_idx.keys())
            while pending:
                rem = self.remaining_analysis_seconds()
                if rem is not None and rem <= 0:
                    break
                done, pending = wait(
                    pending,
                    timeout=rem if rem is not None else None,
                    return_when="FIRST_COMPLETED",
                )
                for fut in done:
                    idx = future_to_idx[fut]
                    try:
                        results[idx] = fut.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("并发分析任务异常(idx=%d): %s", idx, exc)
                        results[idx] = fallback_fn(items[idx])
                        timeout_count += 1
                if not done:
                    # wait 超时且无完成任务
                    break

            for fut in pending:
                fut.cancel()
                idx = future_to_idx[fut]
                results[idx] = fallback_fn(items[idx])
                timeout_count += 1
        finally:
            # wait=False 确保已超时的慢请求不阻塞主线程写出部分报告
            pool.shutdown(wait=False, cancel_futures=True)

        final_results: list[dict[str, Any]] = []
        for idx, res in enumerate(results):
            if res is None:
                final_results.append(fallback_fn(items[idx]))
                timeout_count += 1
            else:
                final_results.append(res)
        return final_results, timeout_count
