"""T1-6 单元测试：首屏覆盖/缺片声明 + config/accounts.yaml W-01 停用 2 账号."""

from __future__ import annotations

import sys
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))

import push_feishu as pf  # noqa: E402
from report_v2.render_md import (  # noqa: E402
    build_coverage_info,
    load_accounts_summary,
    render_report_v2,
)


def test_accounts_yaml_w01_disables_two_dormant_accounts_and_leaves_17_enabled():
    """W-01：停用保留 MZInvest(9951187724) 与 用户1425236713(1425236713)，启用账号精确为 17."""
    cfg_path = PROJECT_ROOT / "config" / "accounts.yaml"
    data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    accounts = data["accounts"]
    by_id = {str(a["id"]): a for a in accounts}

    # 保留不删，且 enabled=false
    assert "9951187724" in by_id
    assert by_id["9951187724"]["name"] == "MZInvest"
    assert by_id["9951187724"]["enabled"] is False

    assert "1425236713" in by_id
    assert by_id["1425236713"]["name"] == "用户1425236713"
    assert by_id["1425236713"]["enabled"] is False

    # 历史移除的港股解码也保持 false
    assert by_id["3075122481"]["enabled"] is False

    enabled = [a for a in accounts if a.get("enabled", True)]
    assert len(enabled) == 17

    summary = load_accounts_summary(cfg_path)
    assert summary["enabled_accounts"] == 17
    assert summary["disabled_accounts"] == 3
    assert "MZInvest" in summary["disabled_account_names"]
    assert "用户1425236713" in summary["disabled_account_names"]


def test_coverage_banner_clean_when_17_of_17_succeed():
    """启用 17/17 全部成功且无拦截/超时：首屏显示覆盖声明，无缺片行."""
    accounts_info = load_accounts_summary()
    md, payload = render_report_v2(
        [],
        date="2026-12-25",
        crawl_stats={
            "total_users": 17,
            "successful": 17,
            "failed": 0,
            "blocked_articles": 0,
            "new_articles": 0,
        },
        accounts_info=accounts_info,
    )
    first_screen = "\n".join(md.splitlines()[:10])
    assert "覆盖声明" in first_screen
    assert "17/17" in first_screen
    assert "缺片" not in first_screen
    assert payload["coverage"]["has_gap"] is False
    assert pf.extract_stats(md)["has_gap"] is False


def test_coverage_banner_shows_gap_on_failed_account():
    """failed=1 时首屏必须输出「缺片」行，并与 push_feishu.extract_stats 对齐."""
    accounts_info = load_accounts_summary()
    md, payload = render_report_v2(
        [],
        date="2026-12-25",
        crawl_stats={
            "total_users": 17,
            "successful": 16,
            "failed": 1,
            "failed_accounts": ["逸修1"],
            "blocked_articles": 0,
        },
        accounts_info=accounts_info,
    )
    first_screen = "\n".join(md.splitlines()[:10])
    assert "覆盖声明" in first_screen
    assert "缺片" in first_screen
    assert "逸修1" in first_screen
    assert payload["coverage"]["has_gap"] is True
    assert pf.extract_stats(md)["has_gap"] is True


def test_coverage_banner_shows_gap_on_blocked_articles():
    """blocked_articles>0 时即使 failed=0 也必须输出「缺片」行."""
    cov = build_coverage_info(
        crawl_stats={
            "total_users": 17,
            "successful": 17,
            "failed": 0,
            "blocked_articles": 2,
        },
        accounts_info={"enabled_accounts": 17, "disabled_accounts": 3},
    )
    assert cov["has_gap"] is True
    assert "风控拦截 2 篇" in cov["gap_summary"]

    md, _ = render_report_v2(
        [],
        date="2026-12-25",
        crawl_stats={
            "total_users": 17,
            "successful": 17,
            "failed": 0,
            "blocked_articles": 2,
        },
        accounts_info={"enabled_accounts": 17, "disabled_accounts": 3},
    )
    assert "缺片" in "\n".join(md.splitlines()[:10])
