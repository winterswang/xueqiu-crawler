#!/usr/bin/env python3
"""价值投资日报 产物哨 —— 判断「今天这条链到底成了没有」。

为什么需要它（2026-11-12）：
  知识库原文同步 10-23~11-12 连续 21 天 100% 失败（KB_ID 失效 → 220004），
  但 run_daily.sh 每天 exit 0、hermes 记 completed successfully、cron-watch 里
  grep 不到 xueqiu —— 四层全断，21 天无人知晓。
  同类还查出 4 次「日报文件不存在」→ 笔记链接为空，同样静默。

设计原则（沿用 B1 产期哨的教训）：
  **看产物，不看心跳**。调度器说 success 不算数，只有「今天的日报文件在、
  链接在、原文真进了库」才算数。三条都是可离线复核的事实。

判据（三条全过才算健康）：
  1. 日报产物：data/daily_reports/<date>.md 存在、>1KB、mtime 不早于当日 08:00
  2. 笔记链接：logs/cron_daily.log 里 <date> 那天取到过 ima.qq.com/note/<id>
  3. 原文入库：当日入选文章在 data/.ima_raw_sync_state.json 里都有 media_id
     （当日无入选文章时跳过此条，视为通过）

退出码：
  0 = 三条全过
  3 = 有判据不通过（输出逐条原因）
  2 = 用法错误
"""

import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DAILY = PROJECT / "data" / "daily_reports"
STATE = PROJECT / "data" / ".ima_raw_sync_state.json"
LOG = PROJECT / "logs" / "cron_daily.log"

PUBLISH_HOUR = 8  # 08:00 应该开始出产物
GRACE_MIN = 90  # 08:00 起 90 分钟内容忍（爬取+14 次 LLM 调用，实测 27~38 分钟）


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
        return False, (
            f"日报 mtime {mtime:%Y-%m-%d %H:%M} 早于当日 {PUBLISH_HOUR:02d}:00，"
            f"可能是昨天残留"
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


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天")
    ap.add_argument("--json", action="store_true", help="机器可读输出")
    a = ap.parse_args()

    now = datetime.now()
    date_str = a.date or now.strftime("%Y-%m-%d")
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError:
        print(f"日期格式不对: {date_str}", file=sys.stderr)
        return 2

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
