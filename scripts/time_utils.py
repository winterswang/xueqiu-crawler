"""雪球发布时间解析与展示格式化（T1-4）。

把雪球列表页返回的相对时间字符串（如 ``昨天 15:50``、``8小时前``、``修改于昨天 13:44``、
``11-24 13:03`` 等）按抓取参考时刻 ``now`` 规范化为绝对 ISO 字符串
``YYYY-MM-DDTHH:MM:SS``，并提供统一的日报头部展示格式 ``MM-DD HH:MM``。
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

_MODIFIED_PREFIX_RE = re.compile(r'^修改于\s*')
_SECONDS_AGO_RE = re.compile(r'^(\d+)\s*秒前$')
_MINUTES_AGO_RE = re.compile(r'^(\d+)\s*分钟前$')
_HOURS_AGO_RE = re.compile(r'^(\d+)\s*小时前$')
_DAYS_AGO_RE = re.compile(r'^(\d+)\s*天前$')
_DAY_WORD_TIME_RE = re.compile(r'^(今天|昨天|前天)\s*(\d{1,2}):(\d{2})(?::(\d{2}))?$')
_MD_TIME_RE = re.compile(r'^(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})(?::(\d{2}))?$')
_YMD_TIME_RE = re.compile(
    r'^(\d{4})-(\d{1,2})-(\d{1,2})(?:[T\s]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?$'
)


def _format_iso(dt: datetime) -> str:
    return dt.replace(microsecond=0, tzinfo=None).strftime('%Y-%m-%dT%H:%M:%S')


def parse_relative_time(raw: str, now: datetime | None = None) -> str | None:
    """将雪球相对/半绝对发布时间解析为 ISO 字符串 ``YYYY-MM-DDTHH:MM:SS``。

    无法解析或为空/``未知``时返回 ``None``（不抛出异常）。
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text or text == '未知':
        return None

    ref = (now or datetime.now()).replace(microsecond=0, tzinfo=None)
    text = _MODIFIED_PREFIX_RE.sub('', text).strip()
    if not text:
        return None

    if text == '刚刚':
        return _format_iso(ref)

    m = _SECONDS_AGO_RE.match(text)
    if m:
        return _format_iso(ref - timedelta(seconds=int(m.group(1))))

    m = _MINUTES_AGO_RE.match(text)
    if m:
        return _format_iso(ref - timedelta(minutes=int(m.group(1))))

    m = _HOURS_AGO_RE.match(text)
    if m:
        return _format_iso(ref - timedelta(hours=int(m.group(1))))

    m = _DAYS_AGO_RE.match(text)
    if m:
        return _format_iso(ref - timedelta(days=int(m.group(1))))

    m = _DAY_WORD_TIME_RE.match(text)
    if m:
        word, hh, mm, ss = (
            m.group(1),
            int(m.group(2)),
            int(m.group(3)),
            int(m.group(4) or 0),
        )
        offset_days = {'今天': 0, '昨天': 1, '前天': 2}[word]
        base = ref - timedelta(days=offset_days)
        try:
            dt = base.replace(hour=hh, minute=mm, second=ss)
        except ValueError:
            return None
        return _format_iso(dt)

    m = _YMD_TIME_RE.match(text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh = int(m.group(4) or 0)
        mm = int(m.group(5) or 0)
        ss = int(m.group(6) or 0)
        try:
            dt = datetime(year, month, day, hh, mm, ss)
        except ValueError:
            return None
        return _format_iso(dt)

    m = _MD_TIME_RE.match(text)
    if m:
        month, day = int(m.group(1)), int(m.group(2))
        hh, mm, ss = int(m.group(3)), int(m.group(4)), int(m.group(5) or 0)
        year = ref.year
        try:
            dt = datetime(year, month, day, hh, mm, ss)
        except ValueError:
            # 例如闰年 02-29 落到平年时回退前一年
            try:
                dt = datetime(year - 1, month, day, hh, mm, ss)
            except ValueError:
                return None
        # 跨年回退：若解析结果比参考时间晚超过 1 天（如 2027-01-02 爬到 12-31 23:50）
        if dt > ref + timedelta(days=1):
            try:
                dt = dt.replace(year=dt.year - 1)
            except ValueError:
                return None
        return _format_iso(dt)

    return None


def format_publish_display(publish_ts: str | None, raw_fallback: str = '') -> str:
    """将 ISO ``publish_ts`` 格式化为日报展示用的 ``MM-DD HH:MM``，不可用时回退。"""
    if publish_ts:
        try:
            dt = datetime.fromisoformat(str(publish_ts).strip())
            return dt.strftime('%m-%d %H:%M')
        except ValueError:
            pass
    fallback = (raw_fallback or '').strip()
    return fallback if fallback else '未知'
