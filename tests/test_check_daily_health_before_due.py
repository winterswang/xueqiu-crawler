#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""健康检查不得在「产出时刻之前」判产物缺失（2026-11-13）。

## 事故

价值投资日报的产出作业跑在 Hermes cron `0 8 * * *`，而这个健康检查会被
cron-watch 每 30 分钟调起一次。00:00 那一轮里：

    日报产物 ❌ 日报文件不存在
    笔记链接 ❌ 2026-11-13 的日志里没有任何 IMA 笔记链接 —— 发布失败

于是每天 00:00 必报一次 P1。产物 08:24 出来后检查转健康，但**告警不会撤销**，
一直躺在队列里；主人 09:20 收到的是一条「4 小时前就已经自愈」的告警。

原来的 `check_report` 是有宽限分支的，但它只在「文件存在、mtime 早于 08:00」
时生效；文件根本不存在时直接判失败。`check_note` 则完全没有时间概念。

## 修法

判据前移到整轮检查：当天且未到 `08:00 + GRACE_MIN` → 直接判「未到点」，
退出 0，不产生任何告警。历史日期（--date 指定）和已过点时刻照常判。

    python3 -m pytest tests/test_check_daily_health_before_due.py -q
"""

import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import check_daily_health as H  # noqa: E402


def _at(y, m, d, hh, mm):
    return datetime(y, m, d, hh, mm)


def test_midnight_is_before_due():
    """00:00 —— 就是这次误报发生的时刻。"""
    now = _at(2026, 11, 13, 0, 0)
    assert H.before_due("2026-11-13", now) is True


def test_just_before_due():
    now = _at(2026, 11, 13, 7, 59)
    assert H.before_due("2026-11-13", now) is True


def test_within_grace_window():
    """08:00 + 90 分钟宽限内，仍算「未到点」。"""
    now = _at(2026, 11, 13, 9, 29)
    assert H.before_due("2026-11-13", now) is True


def test_after_grace_is_judged():
    """过了宽限就该真判了，不能无限容错。"""
    now = _at(2026, 11, 13, 9, 31)
    assert H.before_due("2026-11-13", now) is False


def test_past_date_is_always_judged():
    """查历史日期时不该有宽限——那时产物早该存在。"""
    now = _at(2026, 11, 13, 0, 0)
    assert H.before_due("2026-11-12", now) is False


def test_future_date_is_not_exempt():
    """查未来日期同样不豁免（避免 --date 写错时静默通过）。"""
    now = _at(2026, 11, 13, 0, 0)
    assert H.before_due("2026-11-14", now) is False


def test_grace_matches_constant():
    """边界跟着常量走，别写死 90。"""
    now = datetime(2026, 11, 13, H.PUBLISH_HOUR, 0) + timedelta(minutes=H.GRACE_MIN)
    assert H.before_due("2026-11-13", now) is False
    assert H.before_due("2026-11-13", now - timedelta(minutes=1)) is True
