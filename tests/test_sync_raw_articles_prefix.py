"""T3-3 单测：IMA KB 上传标题前缀（XQ_KB_TITLE_PREFIX，默认 `[价值日报] `，置空回退）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import parse_daily_report
import sync_raw_articles_to_ima as sync_mod


def test_build_upload_title_uses_default_prefix_when_env_unset(monkeypatch):
    monkeypatch.delenv("XQ_KB_TITLE_PREFIX", raising=False)
    assert sync_mod.get_kb_title_prefix() == "[价值日报] "
    assert (
        sync_mod.build_upload_title("6249637706", "SpaceX 算力豪赌")
        == "[价值日报] [6249637706] SpaceX 算力豪赌"
    )


def test_build_upload_title_empty_env_restores_original_format(monkeypatch):
    """显式设置 XQ_KB_TITLE_PREFIX="" 时必须恢复原样（回退开关生效）。"""
    monkeypatch.setenv("XQ_KB_TITLE_PREFIX", "")
    assert sync_mod.get_kb_title_prefix() == ""
    assert (
        sync_mod.build_upload_title("6249637706", "SpaceX 算力豪赌")
        == "[6249637706] SpaceX 算力豪赌"
    )


def test_build_upload_title_supports_custom_prefix_and_avoids_duplication(monkeypatch):
    monkeypatch.setenv("XQ_KB_TITLE_PREFIX", "[投研] ")
    assert (
        sync_mod.build_upload_title("3452146899", "中国宏桥 VS 中海油")
        == "[投研] [3452146899] 中国宏桥 VS 中海油"
    )
    assert (
        sync_mod.build_upload_title("3452146899", "[投研] 中国宏桥 VS 中海油")
        == "[投研] [3452146899] 中国宏桥 VS 中海油"
    )
    # 显式传入 prefix 覆盖环境变量
    assert (
        sync_mod.build_upload_title("3452146899", "标题", prefix="")
        == "[3452146899] 标题"
    )


def test_parse_daily_report_2026_12_25_regression():
    """T3-3 回归验证：不触发真实同步，12-25 日报应准确解析出 6 篇入选文章。"""
    report_dir = Path(__file__).resolve().parent.parent / "data" / "daily_reports"
    if not (report_dir / "2026-12-25.md").exists():
        return
    selected = parse_daily_report.extract_selected_articles(
        "2026-12-25", report_dir=report_dir
    )
    assert len(selected) == 6
