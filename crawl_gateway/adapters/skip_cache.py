"""采集丢弃去重缓存（T1-3）：记住已确定丢弃的 article_id，避免每日重复抓详情。

设计边界（关键）：
1. 仅记录「确定性丢弃」原因：``no_h1_title`` / ``reply_at`` / ``empty_content``。
2. **绝不**记录临时风控拦截（``waf_content`` / ``BLOCKED_WAF``）或未探测条目
   （``non_column_probe_limit``）—— 否则真文章会在 TTL 内被永久漏抓。
3. 命中缓存时**不续期** ``last_seen``，保证 TTL（默认 7 天）到期后自动重探。
4. 开关：环境变量 ``SKIP_CACHE_ENABLED`` 默认开启（``"1"``）；设为 ``"0"`` /
   ``"false"`` / ``"off"`` 立即关闭并回退旧行为，删 ``skip_cache.json`` 亦即刻恢复。
"""

from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timedelta
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_SKIP_CACHE_TTL_DAYS = 7
SKIP_CACHE_FILENAME = "skip_cache.json"

# 仅以下确定性丢弃原因允许写入 skip_cache
CACHEABLE_SKIP_REASONS = frozenset({"no_h1_title", "reply_at", "empty_content"})

_FALSY_ENV = frozenset({"0", "false", "no", "off"})


def is_skip_cache_enabled(explicit: bool | None = None) -> bool:
    """判定 skip_cache 是否启用（显式参数优先，否则读 SKIP_CACHE_ENABLED，默认启用）。"""
    if explicit is not None:
        return bool(explicit)
    raw = os.environ.get("SKIP_CACHE_ENABLED")
    if raw is None:
        return True
    return raw.strip().lower() not in _FALSY_ENV


def _parse_iso(ts: str) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts)
    except ValueError:
        return None


class SkipCache:
    """基于 ``data/skip_cache.json`` 的按用户丢弃去重账本（TTL 默认 7 天）。"""

    def __init__(
        self,
        data_dir: str | Path,
        *,
        enabled: bool | None = None,
        ttl_days: int = DEFAULT_SKIP_CACHE_TTL_DAYS,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.cache_file = self.data_dir / SKIP_CACHE_FILENAME
        self.enabled = is_skip_cache_enabled(enabled)
        self.ttl_days = max(1, int(ttl_days))
        self._data: dict[str, dict[str, dict[str, str]]] = (
            self._load() if self.enabled else {}
        )

    def _load(self) -> dict[str, dict[str, dict[str, str]]]:
        if not self.cache_file.exists():
            return {}
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("读取 skip_cache.json 失败，降级为空缓存: %s", exc)
            return {}
        if not isinstance(raw, dict):
            logger.warning("skip_cache.json 格式非 dict，降级为空缓存")
            return {}
        cleaned: dict[str, dict[str, dict[str, str]]] = {}
        for uid, entries in raw.items():
            if isinstance(uid, str) and isinstance(entries, dict):
                cleaned[uid] = {
                    str(aid): entry
                    for aid, entry in entries.items()
                    if isinstance(entry, dict)
                }
        return cleaned

    def _save(self) -> None:
        if not self.enabled:
            return
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = self.cache_file.with_suffix(".json.tmp")
        tmp_path.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.cache_file)

    def _is_expired(self, entry: dict[str, str], now: datetime) -> bool:
        last_seen = _parse_iso(str(entry.get("last_seen", "")))
        if last_seen is None:
            return True
        # 兼容 naive / aware 混用：统一去掉 tzinfo 比较 wall-clock 差值
        now_cmp = now.replace(tzinfo=None) if now.tzinfo else now
        seen_cmp = last_seen.replace(tzinfo=None) if last_seen.tzinfo else last_seen
        return (now_cmp - seen_cmp) > timedelta(days=self.ttl_days)

    def has_entries(self, user_id: str) -> bool:
        """该用户是否存在缓存条目（空时调用方无需取当前时间）。"""
        return self.enabled and bool(self._data.get(str(user_id)))

    def active_ids(self, user_id: str, now: datetime) -> set[str]:
        """返回该用户在 TTL 内仍有效的已丢弃 article_id 集合（不续期 last_seen）。"""
        if not self.enabled:
            return set()
        entries = self._data.get(str(user_id), {})
        active: set[str] = set()
        for aid, entry in entries.items():
            if not self._is_expired(entry, now):
                active.add(str(aid))
        return active

    def prune(self, now: datetime) -> int:
        """清理所有已过期的条目，返回清理条数。"""
        if not self.enabled:
            return 0
        removed = 0
        empty_users: list[str] = []
        for uid, entries in self._data.items():
            expired_ids = [
                aid for aid, entry in entries.items() if self._is_expired(entry, now)
            ]
            for aid in expired_ids:
                del entries[aid]
                removed += 1
            if not entries:
                empty_users.append(uid)
        for uid in empty_users:
            del self._data[uid]
        if removed:
            self._save()
        return removed

    def record(
        self,
        user_id: str,
        article_id: str,
        reason: str,
        now: datetime,
    ) -> bool:
        """记录一条确定性丢弃；非白名单 reason 或禁用时直接忽略并返回 False。"""
        if not self.enabled:
            return False
        if reason not in CACHEABLE_SKIP_REASONS:
            return False
        uid = str(user_id)
        aid = str(article_id)
        if not uid or not aid:
            return False
        now_iso = now.isoformat()
        user_entries = self._data.setdefault(uid, {})
        existing = user_entries.get(aid)
        first_seen = (
            str(existing.get("first_seen") or now_iso)
            if isinstance(existing, dict)
            else now_iso
        )
        user_entries[aid] = {
            "first_seen": first_seen,
            "last_seen": now_iso,
            "reason": reason,
        }
        self.prune(now)
        self._save()
        return True
