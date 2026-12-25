"""T1-3 单测：skip_cache（TTL 7 天 + 开关 + 确定性丢弃白名单）+ skip_reason + probe=2。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from crawl_gateway.adapters.skip_cache import SkipCache
from crawl_gateway.adapters.xueqiu import SiteAccessError, XueqiuAdapter
from crawl_gateway.compatibility import export_last_crawl_stats
from crawl_gateway.models import AttemptStatus
from crawl_gateway.orchestrator import TaskSpec

USER_ID = "5739488179"
TASK = TaskSpec("user_timeline", USER_ID)


class _FakeClient:
    def __init__(
        self,
        articles: list[dict],
        details: list[dict] | None = None,
        detail_error: Exception | None = None,
    ) -> None:
        self.articles = articles
        self.details = list(details or [])
        self.detail_error = detail_error
        self.detail_calls: list[str] = []

    def list_user_articles(self, user_id: str, count: int) -> list[dict]:
        return self.articles[:count]

    def get_article_content(self, url: str) -> dict:
        self.detail_calls.append(url)
        if self.detail_error is not None:
            raise self.detail_error
        if self.details:
            return self.details.pop(0)
        return {"title": "Detail title", "content": "Detail body"}


def _write_accounts(path: Path) -> None:
    path.write_text(
        yaml.safe_dump(
            {"accounts": [{"id": USER_ID, "name": "TestUser", "enabled": True}]}
        ),
        encoding="utf-8",
    )


def _article(
    article_id: str, *, title: str = "List title", is_column: bool = True
) -> dict:
    return {
        "article_id": article_id,
        "title": title,
        "author": "TestUser",
        "time": "10-06 08:00",
        "likes": 0,
        "replies": 0,
        "is_column": is_column,
        "url": f"https://xueqiu.com/{USER_ID}/{article_id}",
    }


def test_skip_cache_records_and_skips_next_day_until_ttl_expires(tmp_path):
    accounts = tmp_path / "accounts.yaml"
    _write_accounts(accounts)
    data_dir = tmp_path / "data"
    day1 = datetime(2026, 12, 25, 8, 5, 0)

    # 第一天：两篇确定性丢弃（回复@ + 无可用标题）
    c1 = _FakeClient(
        [
            _article("101", title="回复@某人: 同意"),
            _article("102", title="查看图片"),
        ],
        details=[
            {"title": "回复@某人: 同意", "content": "短回复"},
            {"title": "雪球-聪明的投资者都在这里", "content": "来源：雪球App"},
        ],
    )
    adapter1 = XueqiuAdapter(
        client=c1,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: day1,
        is_error_content=lambda _t, _c: False,
    )
    r1 = adapter1.execute(TASK, "opencli")
    assert r1.status == AttemptStatus.NO_UPDATE
    assert r1.skip_reasons_dict == {"no_h1_title": 1, "reply_at": 1}
    assert len(c1.detail_calls) == 2

    cache_payload = json.loads(
        (data_dir / "skip_cache.json").read_text(encoding="utf-8")
    )
    assert cache_payload[USER_ID]["101"]["reason"] == "reply_at"
    assert cache_payload[USER_ID]["102"]["reason"] == "no_h1_title"

    # 第二天（TTL 内）：直接命中 skip_cache，0 次详情抓取
    day2 = day1 + timedelta(days=1)
    c2 = _FakeClient([_article("101"), _article("102")])
    adapter2 = XueqiuAdapter(
        client=c2,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: day2,
        is_error_content=lambda _t, _c: False,
    )
    r2 = adapter2.execute(TASK, "opencli")
    assert r2.status == AttemptStatus.DUPLICATE
    assert c2.detail_calls == []
    assert r2.skip_reasons_dict == {"skip_cache_hit": 2}

    # 第 7 天（边界内仍命中，且此前命中未续期 last_seen）
    day7 = day1 + timedelta(days=7)
    c7 = _FakeClient([_article("101")])
    adapter7 = XueqiuAdapter(
        client=c7,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: day7,
        is_error_content=lambda _t, _c: False,
    )
    r7 = adapter7.execute(TASK, "opencli")
    assert r7.status == AttemptStatus.DUPLICATE
    assert c7.detail_calls == []

    # 第 8 天（TTL 过期 → 允许重抓）
    day8 = day1 + timedelta(days=8)
    c8 = _FakeClient(
        [_article("101")],
        details=[{"title": "新标题", "content": "恢复后的正文"}],
    )
    adapter8 = XueqiuAdapter(
        client=c8,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: day8,
        is_error_content=lambda _t, _c: False,
    )
    r8 = adapter8.execute(TASK, "opencli")
    assert r8.status == AttemptStatus.SUCCESS
    assert len(c8.detail_calls) == 1


def test_skip_cache_never_caches_waf_or_probe_limit(tmp_path):
    """WAF 拦截和 probe 超限绝不能写进 skip_cache，防止真文章被永久漏抓。"""
    accounts = tmp_path / "accounts.yaml"
    _write_accounts(accounts)
    data_dir = tmp_path / "data"
    now = datetime(2026, 12, 25, 8, 5, 0)

    # 1. SiteAccessError(BLOCKED_WAF)
    c_waf_exc = _FakeClient(
        [_article("201")],
        detail_error=SiteAccessError(AttemptStatus.BLOCKED_WAF, "waf"),
    )
    r_waf1 = XueqiuAdapter(
        client=c_waf_exc,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: now,
        is_error_content=lambda _t, _c: False,
    ).execute(TASK, "opencli")
    assert r_waf1.status == AttemptStatus.BLOCKED_WAF
    assert r_waf1.skip_reasons_dict == {"waf_content": 1}
    assert not (data_dir / "skip_cache.json").exists()

    # 2. 正文命中风控页
    c_waf_body = _FakeClient(
        [_article("202")],
        details=[{"title": "Block", "content": "slider"}],
    )
    r_waf2 = XueqiuAdapter(
        client=c_waf_body,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: now,
        is_error_content=lambda _t, c: "slider" in c,
    ).execute(TASK, "opencli")
    assert r_waf2.status == AttemptStatus.BLOCKED_WAF
    assert r_waf2.skip_reasons_dict == {"waf_content": 1}
    assert not (data_dir / "skip_cache.json").exists()

    # 3. non_column_probe_limit（第 3 篇非专栏未被探测，不能入缓存）
    c_probe = _FakeClient(
        [
            _article("301", is_column=False),
            _article("302", is_column=False),
            _article("303", is_column=False),
        ]
    )
    r_probe = XueqiuAdapter(
        client=c_probe,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: now,
        is_error_content=lambda _t, _c: False,
    ).execute(TASK, "opencli")
    assert r_probe.saved_articles == 2
    assert r_probe.skip_reasons_dict == {"non_column_probe_limit": 1}
    assert not (data_dir / "skip_cache.json").exists()


def test_skip_cache_env_switch_disables_reading_and_writing(monkeypatch, tmp_path):
    accounts = tmp_path / "accounts.yaml"
    _write_accounts(accounts)
    data_dir = tmp_path / "data"
    now = datetime(2026, 12, 25, 8, 5, 0)

    # 先在启用状态下写入一条
    cache = SkipCache(data_dir, enabled=True)
    assert cache.record(USER_ID, "401", "no_h1_title", now) is True

    # 设环境变量关闭 → 不读缓存也不写缓存
    monkeypatch.setenv("SKIP_CACHE_ENABLED", "0")
    c = _FakeClient(
        [_article("401", title="查看图片")],
        details=[{"title": "雪球-聪明的投资者都在这里", "content": "来源：雪球App"}],
    )
    adapter = XueqiuAdapter(
        client=c,
        data_dir=data_dir,
        accounts_path=accounts,
        now=lambda: now,
        is_error_content=lambda _t, _c: False,
    )
    adapter.execute(TASK, "opencli")
    assert len(c.detail_calls) == 1


def test_skip_cache_survives_corrupted_json_file(tmp_path):
    cache_file = tmp_path / "skip_cache.json"
    cache_file.write_text("{corrupt json", encoding="utf-8")
    cache = SkipCache(tmp_path, enabled=True)
    assert cache.active_ids(USER_ID, datetime(2026, 12, 25, 8, 0)) == set()


def test_export_last_crawl_stats_includes_skip_reasons(tmp_path):
    path = export_last_crawl_stats(
        summary={
            "successful": 17,
            "failed": 0,
            "new_articles": 10,
            "blocked_articles": 0,
            "skip_reasons": {"skip_cache_hit": 20, "non_column_probe_limit": 5},
        },
        total_tasks=17,
        data_dir=tmp_path,
        now=datetime(2026, 12, 25, 8, 12),
    )
    assert path is not None
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["skip_reasons"] == {
        "non_column_probe_limit": 5,
        "skip_cache_hit": 20,
    }
