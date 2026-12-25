"""T1-4 单测：相对发布时间绝对化（publish_ts）+ 展示格式化 + W-02 删除全 0 互动行。"""

from __future__ import annotations

import json
from datetime import datetime

import pytest
import yaml

from crawl_gateway.adapters.xueqiu import ArticleStore, XueqiuAdapter
from crawl_gateway.models import AttemptStatus
from crawl_gateway.orchestrator import TaskSpec
from scripts.time_utils import format_publish_display, parse_relative_time

REF_NOW = datetime(2026, 12, 25, 8, 15, 30)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("刚刚", "2026-12-25T08:15:30"),
        ("45秒前", "2026-12-25T08:14:45"),
        ("24分钟前", "2026-12-25T07:51:30"),
        ("8小时前", "2026-12-25T00:15:30"),
        ("2天前", "2026-12-23T08:15:30"),
        ("今天 07:30", "2026-12-25T07:30:00"),
        ("昨天 15:50", "2026-12-24T15:50:00"),
        ("前天 23:10", "2026-12-23T23:10:00"),
        ("修改于昨天 13:44", "2026-12-24T13:44:00"),
        ("修改于8小时前", "2026-12-25T00:15:30"),
        ("修改于24分钟前", "2026-12-25T07:51:30"),
        ("修改于11-19 23:10", "2026-11-19T23:10:00"),
        ("12-23 18:23", "2026-12-23T18:23:00"),
        ("2026-12-20 09:05", "2026-12-20T09:05:00"),
        ("2026-12-20", "2026-12-20T00:00:00"),
    ],
)
def test_parse_relative_time_variants(raw, expected):
    assert parse_relative_time(raw, now=REF_NOW) == expected


def test_parse_relative_time_year_rollover():
    """跨年场景：2027-01-02 抓到 12-31 23:50 应解析为 2026-12-31。"""
    jan2 = datetime(2027, 1, 2, 8, 5, 0)
    assert parse_relative_time("12-31 23:50", now=jan2) == "2026-12-31T23:50:00"
    assert parse_relative_time("昨天 22:10", now=datetime(2027, 1, 1, 8, 0, 0)) == (
        "2026-12-31T22:10:00"
    )


@pytest.mark.parametrize("raw", ["", "   ", "未知", "非法格式", None])
def test_parse_relative_time_invalid_returns_none(raw):
    assert parse_relative_time(raw, now=REF_NOW) is None


def test_format_publish_display():
    assert format_publish_display("2026-12-24T15:50:00", "昨天 15:50") == "12-24 15:50"
    assert format_publish_display(None, "昨天 15:50") == "昨天 15:50"
    assert format_publish_display("", "") == "未知"
    assert format_publish_display("not-an-iso", "8小时前") == "8小时前"


def test_adapter_saves_publish_ts_and_omits_zero_interaction_line(tmp_path):
    """T1-4 + W-02：索引存 publish_ts 保留 publish_time；md 头部不再输出全 0 点赞/评论行。"""
    user_id = "6249637706"
    accounts = tmp_path / "accounts.yaml"
    accounts.write_text(
        yaml.safe_dump(
            {"accounts": [{"id": user_id, "name": "海豚研究君", "enabled": True}]}
        ),
        encoding="utf-8",
    )

    class _Client:
        def list_user_articles(self, uid: str, count: int) -> list[dict]:
            return [
                {
                    "article_id": "422186884",
                    "title": "列表标题",
                    "author": "海豚研究君",
                    "time": "昨天 15:50",
                    "likes": 0,
                    "replies": 0,
                    "is_column": True,
                    "url": f"https://xueqiu.com/{uid}/422186884",
                }
            ]

        def get_article_content(self, url: str) -> dict:
            return {
                "title": "雪球-聪明的投资者都在这里",
                "body_title": "2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？",
                "content": "# 2500 亿扫货英伟达！SpaceX 的算力豪赌能成吗？\n\n正文",
            }

    adapter = XueqiuAdapter(
        client=_Client(),
        data_dir=tmp_path / "data",
        accounts_path=accounts,
        now=lambda: REF_NOW,
        is_error_content=lambda _t, _c: False,
    )
    res = adapter.execute(TaskSpec("user_timeline", user_id), "opencli")
    assert res.status == AttemptStatus.SUCCESS

    index = json.loads((tmp_path / "data" / "index.json").read_text(encoding="utf-8"))
    rec = index["articles"][f"{user_id}_422186884"]
    assert rec["publish_time"] == "昨天 15:50"
    assert rec["publish_ts"] == "2026-12-24T15:50:00"

    md = (tmp_path / "data" / user_id / "422186884.md").read_text(encoding="utf-8")
    assert "点赞：" not in md
    assert "评论：" not in md
    assert "作者：海豚研究君 | 发布时间：昨天 15:50" in md


def test_render_markdown_omits_likes_and_comments_line():
    md = ArticleStore._render_markdown(
        {
            "title": "T",
            "author": "A",
            "publish_time": "昨天 15:50",
            "likes": 0,
            "comments": 0,
            "url": "https://xueqiu.com/1/2",
            "content": "Body",
        },
        REF_NOW,
    )
    assert "点赞：" not in md
    assert "评论：" not in md
