"""V2.1 跨日主线轻量版（D）—— 读近 7 日 `{date}.json`，同 `event_key` / 主标的打「续」标记。

约束（验收红线）：
- 零 LLM：本模块不 import 任何 analyzer / llm 模块，仅做 `json` 文件读取 + 内存 dict 匹配；
- 只读：绝不写回任何历史产物，不影响 `{date}.json` / `{date}.md` / `.last_run_meta.json`；
- 幂等：`load_history` 对缺失 / 损坏的历史文件静默跳过，无任何历史时返回 `None`（渲染层据此 0 标记、不报错）。

匹配语义：
- `event_key` 优先（归一化：去首尾空白 + 小写），命中即用；
- 主标的 `stocks[0]` 回退（归一化：去空白 + 小写 + 剥离括号内市场代码）；
- `prev_count_7d` = 近 7 日窗口内（不含当日）同 `event_key` / 主标的中选文章出现过的**天数**（按日去重）。
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

# 只索引这两档「入选」文章（参考 / 市场资讯不参与跨日主线）
_HISTORY_PRIORITIES = frozenset({"must_read", "worth_reading"})


def normalize_stock(symbol: str) -> str:
    """归一化主标的 / event_key：去首尾空白 + 小写。"""
    return (symbol or "").strip().lower()


def _bare_stock(symbol: str) -> str:
    """剥离括号内市场代码，仅保留名称部分（「腾讯控股(00700.HK)」→「腾讯控股」）。"""
    s = normalize_stock(symbol)
    if not s:
        return ""
    idx = s.find("(")
    return s[:idx].strip() if idx > 0 else s


class CrossdayHistory:
    """近 7 日入选文章（must_read / worth_reading）的 event_key / 主标的 历史索引。

    内部按 key 保存：最近一次命中的 `{date, summary, url}` 与出现过的天数集合。
    `load_history` 按「旧 → 新」日期顺序写入，保证最终保留的记录为最近一日。
    """

    def __init__(self) -> None:
        self._event_latest: dict[str, dict[str, str]] = {}
        self._stock_latest: dict[str, dict[str, str]] = {}
        self._event_days: dict[str, set[str]] = {}
        self._stock_days: dict[str, set[str]] = {}

    def add(
        self,
        date: str,
        event_key: str,
        stock: str,
        summary: str,
        url: str,
    ) -> None:
        """登记一条历史入选文章（按旧 → 新日期顺序调用，最近日期覆盖旧记录）。"""
        rec = {"date": date, "summary": summary, "url": url}
        if event_key:
            ek = normalize_stock(event_key)
            self._event_latest[ek] = rec
            self._event_days.setdefault(ek, set()).add(date)
        if stock:
            sk = _bare_stock(stock)
            self._stock_latest[sk] = rec
            self._stock_days.setdefault(sk, set()).add(date)

    def find(self, event_key: str, stocks: list[str] | None) -> dict[str, Any] | None:
        """event_key 优先 → 主标的（stocks[0]）回退；返回 continuation dict 或 None。"""
        if event_key:
            ek = normalize_stock(event_key)
            if ek in self._event_latest:
                rec = self._event_latest[ek]
                return {
                    "prev_date": rec["date"],
                    "prev_count_7d": len(self._event_days[ek]),
                    "prev_summary": rec["summary"],
                    "prev_url": rec["url"],
                    "match_by": "event_key",
                }
        stocks = stocks or []
        if stocks and stocks[0]:
            sk = _bare_stock(stocks[0])
            if sk in self._stock_latest:
                rec = self._stock_latest[sk]
                return {
                    "prev_date": rec["date"],
                    "prev_count_7d": len(self._stock_days[sk]),
                    "prev_summary": rec["summary"],
                    "prev_url": rec["url"],
                    "match_by": "stock",
                }
        return None


def load_history(
    report_dir: str | Path,
    date: str,
    days: int = 7,
) -> CrossdayHistory | None:
    """加载 `date` 之前近 `days` 日的 `{date}.json`，索引入选文章的 event_key 与主标的。

    参数：
        report_dir: 存放 `{YYYY-MM-DD}.json` 的目录（生产 `data/daily_reports/` 或影子 `data/daily_reports_v2/`）。
        date: 当日（不含当日，窗口为 date-1 … date-days）。
        days: 回溯天数（默认 7）。

    返回：
        `CrossdayHistory`；窗口内无任何可读历史时返回 `None`。
    """
    report_path = Path(report_dir)
    try:
        today = datetime.strptime(date, "%Y-%m-%d")
    except (TypeError, ValueError):
        today = datetime.now()

    hist = CrossdayHistory()
    found_any = False
    # 旧 → 新：最近日期最后写入，`_*_latest` 最终保留最近一日记录
    for offset in range(days, 0, -1):
        past_date = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        jf = report_path / f"{past_date}.json"
        if not jf.exists():
            continue
        try:
            payload = json.loads(jf.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(payload, dict):
            continue
        for art in payload.get("articles") or []:
            if not isinstance(art, dict):
                continue
            if art.get("priority") not in _HISTORY_PRIORITIES:
                continue
            ek = str(art.get("event_key") or "").strip()
            stocks = art.get("stocks") or []
            stock0 = str(stocks[0]).strip() if stocks else ""
            summary = str(art.get("summary") or "").strip()
            url = str(art.get("url") or "").strip()
            # 无 event_key 且无主标的的文章无法参与后续匹配，跳过
            if not ek and not stock0:
                continue
            hist.add(past_date, ek, stock0, summary, url)
            found_any = True

    return hist if found_any else None
