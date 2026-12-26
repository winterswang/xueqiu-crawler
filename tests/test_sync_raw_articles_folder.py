"""T-04 B′ 单测：日报原文严格同步到「雪球内容数据/原始内容」文件夹。

仅验证 scripts/sync_raw_articles_to_ima.py + 共享 ima_kb_uploader.upload_file_strict；
所有外部 I/O 用合成 API / 本地 COS 子进程桩，不触网、不触生产数据。
"""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import check_daily_health
import sync_raw_articles_to_ima as sync_mod
from xueqiu_analyzer import ima_kb_uploader

DATE = "2026-12-26"
KB_ID = "kb_synth_unique_001"
FOLDER_ID = "folder_synth_target_001"
FOLDER_NAME = "原始内容"
KB_NAME = "雪球内容数据"


def _ok_check(is_repeated=False, name="doc"):
    return {
        "code": 0,
        "data": {"results": [{"name": name, "is_repeated": is_repeated}]},
    }


def _ok_create(media_id, seq):
    return {
        "code": 0,
        "data": {
            "media_id": media_id,
            "cos_credential": {
                "secret_id": "sid",
                "secret_key": "skey",
                "token": "tok",
                "bucket_name": "bucket",
                "region": "ap-gz",
                "cos_key": f"cos/key/{seq}",
            },
        },
    }


def _ok_add(body, media_id):
    return {"code": 0, "data": {"media_id": media_id}}


def _folder_item(
    *,
    title,
    media_id,
    media_type,
    parent_folder_id,
    kb_id=None,
):
    item = {
        "title": title,
        "media_id": media_id,
        "media_type": media_type,
        "parent_folder_id": parent_folder_id,
    }
    if kb_id:
        item["knowledge_base_id"] = kb_id
    return item


def _root_page(items, *, is_end=True, next_cursor=""):
    return {
        "code": 0,
        "data": {
            "knowledge_list": items,
            "is_end": is_end,
            "next_cursor": next_cursor,
        },
    }


class FakeIma:
    """合成 IMA OpenAPI 状态机；记录调用以便断言顺序、参数与零调用。"""

    def __init__(
        self,
        *,
        kb_id=KB_ID,
        folder_id=FOLDER_ID,
        kb_pages=None,
        root_pages=None,
        folder_items=None,
        folder_pages=None,
        repeated_by_folder=None,
        check_response=None,
        check_error=None,
        create_response=None,
        create_error=None,
        add_response=None,
        add_error=None,
        add_behavior="ok",
        folder_transform=None,
        filter_folder_by_parent=False,
        folder_list_error=None,
        kb_error=None,
    ):
        self.kb_id = kb_id
        self.folder_id = folder_id
        self.kb_pages = kb_pages or [
            {
                "code": 0,
                "data": {
                    "info_list": [
                        {"kb_name": f"{KB_NAME}备份", "kb_id": "kb_backup_noise"},
                        {"kb_name": KB_NAME, "kb_id": kb_id},
                    ],
                    "is_end": True,
                },
            }
        ]
        self.root_pages = root_pages or [
            _root_page(
                [
                    _folder_item(
                        title=FOLDER_NAME,
                        media_id="folder_wrong_type",
                        media_type=13,
                        parent_folder_id=kb_id,
                    ),
                    _folder_item(
                        title=FOLDER_NAME,
                        media_id="folder_wrong_parent",
                        media_type=99,
                        parent_folder_id="folder_elsewhere",
                    ),
                    _folder_item(
                        title=FOLDER_NAME,
                        media_id=folder_id,
                        media_type=99,
                        parent_folder_id=kb_id,
                    ),
                ]
            )
        ]
        self.folder_items = list(folder_items or [])
        self.folder_pages = list(folder_pages) if folder_pages is not None else None
        self.repeated_by_folder = dict(repeated_by_folder or {})
        self.check_response = check_response
        self.check_error = check_error
        self.create_response = create_response
        self.create_error = create_error
        self.add_response = add_response
        self.add_error = add_error
        self.add_behavior = add_behavior
        self.folder_transform = folder_transform
        self.filter_folder_by_parent = filter_folder_by_parent
        self.folder_list_error = folder_list_error
        self.kb_error = kb_error
        self.calls = []
        self.created_media_ids = []
        self._kb_index = 0
        self._root_index = 0
        self._folder_index = 0
        self._seq = 0

    def paths(self, prefix=None):
        if prefix is None:
            return [p for p, _ in self.calls]
        return [p for p, _ in self.calls if p == prefix]

    def bodies(self, prefix):
        return [b for p, b in self.calls if p == prefix]

    def _next_page(self, pages, index):
        page = pages[min(index, len(pages) - 1)]
        if isinstance(page, Exception):
            raise page
        return page

    def __call__(self, path, body, timeout=30):
        if path.startswith("/openapi/wiki/v1/"):
            path = path.rsplit("/", 1)[-1]
        self.calls.append((path, dict(body)))
        if path == "search_knowledge_base":
            if self.kb_error is not None:
                raise self.kb_error
            page = self._next_page(self.kb_pages, self._kb_index)
            self._kb_index += 1
            return page
        if path == "get_knowledge_list":
            if body.get("folder_id"):
                if self.folder_list_error is not None:
                    if isinstance(self.folder_list_error, Exception):
                        raise self.folder_list_error
                    raise RuntimeError(self.folder_list_error)
                if self.folder_pages is not None:
                    page = self._next_page(self.folder_pages, self._folder_index)
                    self._folder_index += 1
                    return page
                items = [dict(it) for it in self.folder_items]
                if self.filter_folder_by_parent:
                    items = [
                        it
                        for it in items
                        if it.get("parent_folder_id") == body["folder_id"]
                    ]
                if self.folder_transform is not None:
                    items = self.folder_transform(items)
                return {
                    "code": 0,
                    "data": {
                        "knowledge_list": items,
                        "is_end": True,
                    },
                }
            page = self._next_page(self.root_pages, self._root_index)
            self._root_index += 1
            return page
        if path == "check_repeated_names":
            if self.check_error is not None:
                raise self.check_error
            if self.check_response is not None:
                return self.check_response
            folder_id = body.get("folder_id")
            repeated = bool(self.repeated_by_folder.get(folder_id, False))
            name = body["params"][0]["name"]
            return _ok_check(is_repeated=repeated, name=name)
        if path == "create_media":
            if self.create_error is not None:
                raise self.create_error
            if self.create_response is not None:
                return self.create_response
            self._seq += 1
            media_id = f"mid_synth_{self._seq:03d}"
            self.created_media_ids.append(media_id)
            return _ok_create(media_id, self._seq)
        if path == "add_knowledge":
            media_id = body.get("media_id", "")
            if self.add_error is not None:
                if self.add_behavior == "raise_after_add":
                    self.folder_items.append(
                        _folder_item(
                            title=body.get("title", ""),
                            media_id=media_id,
                            media_type=body.get("media_type"),
                            parent_folder_id=body.get("folder_id"),
                        )
                    )
                raise self.add_error
            if self.add_response is not None:
                return self.add_response
            if self.add_behavior == "ok":
                self.folder_items.append(
                    _folder_item(
                        title=body.get("title", ""),
                        media_id=media_id,
                        media_type=body.get("media_type"),
                        parent_folder_id=body.get("folder_id"),
                    )
                )
            return _ok_add(body, media_id)
        raise AssertionError(f"unexpected IMA path: {path}")


class Harness:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.data_dir = tmp_path / "data"
        (self.data_dir / "daily_reports").mkdir(parents=True)
        self.state_file = self.data_dir / ".ima_raw_sync_state.json"
        monkeypatch.setattr(sync_mod, "DATA_DIR", self.data_dir)
        monkeypatch.setattr(sync_mod, "SYNC_STATE_FILE", self.state_file)
        monkeypatch.delenv("XQ_IMA_KB_ID", raising=False)
        monkeypatch.delenv("XQ_KB_TITLE_PREFIX", raising=False)
        self.cos_calls = []
        script = tmp_path / "cos-upload.cjs"
        script.write_text("// stub", encoding="utf-8")
        monkeypatch.setattr(ima_kb_uploader, "COS_UPLOAD_SCRIPT", str(script))

        def fake_run(cmd, **kwargs):
            self.cos_calls.append((cmd, kwargs))
            return SimpleNamespace(returncode=0, stdout="Upload successful", stderr="")

        monkeypatch.setattr(ima_kb_uploader.subprocess, "run", fake_run)

    def use_fake(self, fake):
        self.monkeypatch.setattr(sync_mod, "_ima_api", fake)
        return fake

    def write_day(self, selected=(), references=(), date=DATE):
        lines = ["# 合成日报", "", "### 🔴 必读"]
        for idx, (uid, pid, title) in enumerate(selected, 1):
            lines.extend(
                [
                    f"#### {idx}. {title}",
                    f"- **链接**：https://xueqiu.com/{uid}/{pid}",
                    "",
                ]
            )
            raw_dir = self.data_dir / uid
            raw_dir.mkdir(exist_ok=True)
            raw = raw_dir / f"{pid}.md"
            raw.write_text(f"# {title}\n\n" + "正文内容" * 30, encoding="utf-8")
        if references:
            lines.append("### 🔵 参考")
            for uid, pid, title in references:
                lines.append(f"1. [{title}](https://xueqiu.com/{uid}/{pid})")
        report = self.data_dir / "daily_reports" / f"{date}.md"
        report.write_text("\n".join(lines), encoding="utf-8")

    def raw_path(self, uid, pid):
        return self.data_dir / uid / f"{pid}.md"

    def run(self, date=DATE):
        self.monkeypatch.setattr(
            sys, "argv", ["sync_raw_articles_to_ima.py", "--date", date]
        )
        return sync_mod.main()

    def state(self):
        if not self.state_file.exists():
            return {}
        return json.loads(self.state_file.read_text(encoding="utf-8"))


@pytest.fixture
def harness(tmp_path, monkeypatch):
    return Harness(tmp_path, monkeypatch)


# ── 名称解析与 fail-closed ──────────────────────────────────────────────────


def test_resolve_kb_paginated_exact_unique_without_get_addable():
    pages = [
        {
            "code": 0,
            "data": {
                "info_list": [
                    {"kb_name": "雪球内容数据备份", "kb_id": "kb_near_1"},
                    {"kb_name": "雪球数据", "kb_id": "kb_near_2"},
                ],
                "is_end": False,
                "next_cursor": "cursor_2",
            },
        },
        {
            "code": 0,
            "data": {
                "info_list": [{"kb_name": "雪球内容数据备份", "kb_id": "kb_near_3"}],
                "is_end": False,
                "next_cursor": "cursor_3",
            },
        },
        {
            "code": 0,
            "data": {
                "info_list": [{"kb_name": "雪球内容数据", "kb_id": "kb_exact_3"}],
                "is_end": True,
            },
        },
    ]
    fake = FakeIma(kb_pages=pages)
    kb_id, err = sync_mod.resolve_kb_id("雪球内容数据", api=fake)
    assert (kb_id, err) == ("kb_exact_3", None)
    assert [b["cursor"] for b in fake.bodies("search_knowledge_base")] == [
        "",
        "cursor_2",
        "cursor_3",
    ]
    assert [b["limit"] for b in fake.bodies("search_knowledge_base")] == [20, 20, 20]
    assert "get_addable_knowledge_base_list" not in fake.paths()


@pytest.mark.parametrize(
    "fake_kwargs,expected",
    [
        (
            {"kb_pages": [{"code": 0, "data": {"info_list": [], "is_end": True}}]},
            "kb_not_found",
        ),
        (
            {
                "kb_pages": [
                    {
                        "code": 0,
                        "data": {
                            "info_list": [
                                {"kb_name": "雪球内容数据", "kb_id": "kb_1"},
                                {"kb_name": "雪球内容数据", "kb_id": "kb_2"},
                            ],
                            "is_end": True,
                        },
                    }
                ]
            },
            "kb_ambiguous",
        ),
        (
            {"kb_pages": [{"code": 110001, "msg": "denied"}]},
            "kb_lookup_failed",
        ),
        (
            {"kb_pages": [{"code": 0, "data": {"is_end": True}}]},
            "kb_lookup_invalid",
        ),
        (
            {"kb_pages": [{"code": 0, "data": {"info_list": [], "is_end": False}}]},
            "kb_pagination_incomplete",
        ),
        ({"kb_error": RuntimeError("network down")}, "kb_lookup_error"),
    ],
)
def test_resolve_kb_fail_closed_cases(fake_kwargs, expected):
    fake = FakeIma(**fake_kwargs)
    kb_id, err = sync_mod.resolve_kb_id("雪球内容数据", api=fake)
    assert kb_id is None
    assert err is not None and err.startswith(expected)


def test_resolve_folder_paginated_strict_type_parent_and_fail_closed():
    pages = [
        _root_page(
            [
                _folder_item(
                    title="原始内容",
                    media_id="wrong_type",
                    media_type=13,
                    parent_folder_id=KB_ID,
                ),
                _folder_item(
                    title="原始内容",
                    media_id="wrong_parent",
                    media_type=99,
                    parent_folder_id="folder_other_parent",
                ),
            ],
            is_end=False,
            next_cursor="p2",
        ),
        _root_page(
            [
                _folder_item(
                    title="原始内容",
                    media_id=FOLDER_ID,
                    media_type=99,
                    parent_folder_id=KB_ID,
                )
            ],
            is_end=True,
        ),
    ]
    fake = FakeIma(root_pages=pages)
    fid, err = sync_mod.resolve_folder_id(KB_ID, "原始内容", api=fake)
    assert (fid, err) == (FOLDER_ID, None)
    assert [b["cursor"] for b in fake.bodies("get_knowledge_list")] == ["", "p2"]

    cases = [
        ([_root_page([], is_end=True)], "folder_not_found"),
        (
            [
                _root_page(
                    [
                        _folder_item(
                            title="原始内容",
                            media_id="f_a",
                            media_type=99,
                            parent_folder_id=KB_ID,
                        ),
                        _folder_item(
                            title="原始内容",
                            media_id="f_b",
                            media_type=99,
                            parent_folder_id=KB_ID,
                        ),
                    ]
                )
            ],
            "folder_ambiguous",
        ),
        ([{"code": 110001, "msg": "denied"}], "folder_list_failed"),
        (
            [_root_page([], is_end=False, next_cursor="")],
            "folder_pagination_incomplete",
        ),
        ([RuntimeError("network down")], "folder_list_error"),
    ]
    for root_pages, expected in cases:
        fake2 = FakeIma(root_pages=root_pages)
        got_id, got_err = sync_mod.resolve_folder_id(KB_ID, "原始内容", api=fake2)
        assert got_id is None
        assert got_err is not None and got_err.startswith(expected)


def test_same_name_in_other_folder_does_not_block_target_folder_upload(harness):
    """根目录/其他夹存在同名，不影响目标夹查重与落夹。"""
    title = "同名跨目录测试"
    harness.write_day(selected=[("10001", "20001", title)])
    upload_title = "[价值日报] [10001] 同名跨目录测试"
    fake = FakeIma(
        folder_items=[
            _folder_item(
                title=upload_title,
                media_id="mid_in_other_folder",
                media_type=13,
                parent_folder_id="folder_elsewhere",
            )
        ],
        repeated_by_folder={FOLDER_ID: False},
        filter_folder_by_parent=True,
    )
    harness.use_fake(fake)
    assert harness.run() == 0
    check_body = fake.bodies("check_repeated_names")[0]
    add_body = fake.bodies("add_knowledge")[0]
    assert check_body["folder_id"] == FOLDER_ID
    assert add_body["folder_id"] == FOLDER_ID
    assert harness.state()[f"{DATE}:10001:20001"]["media_id"] == "mid_synth_001"


def test_env_conflict_fails_closed_and_env_never_fallback(harness, caplog):
    harness.write_day(selected=[("10001", "20001", "环境冲突")])
    fake = harness.use_fake(FakeIma())
    harness.monkeypatch.setenv("XQ_IMA_KB_ID", "kb_conflicting_env")

    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        rc = harness.run()

    assert rc == 1
    assert fake.paths("check_repeated_names") == []
    assert fake.paths("create_media") == []
    assert fake.paths("add_knowledge") == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert "kb_env_conflict" in entry["last_error"]
    assert "成功: 0, 失败: 1" in caplog.text

    # 解析失败时即便配置了 ID 也绝不回退使用
    harness.monkeypatch.setenv("XQ_IMA_KB_ID", "kb_conflicting_env")
    harness.state_file.unlink(missing_ok=True)
    fake2 = harness.use_fake(
        FakeIma(kb_pages=[{"code": 0, "data": {"info_list": [], "is_end": True}}])
    )
    assert harness.run() == 1
    assert fake2.paths("check_repeated_names") == []
    assert fake2.paths("create_media") == []
    assert fake2.paths("add_knowledge") == []
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] is None
    assert entry2["fail_count"] == 0
    assert "kb_not_found" in entry2["last_error"]


def test_folder_failure_no_quota_burn_and_retry_succeeds_after_fix(harness, caplog):
    harness.write_day(
        selected=[
            ("10001", "20001", "修复后重试一"),
            ("10002", "20002", "修复后重试二"),
        ]
    )
    bad = harness.use_fake(FakeIma(root_pages=[_root_page([], is_end=True)]))
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        rc = harness.run()

    assert rc == 1
    assert bad.paths("check_repeated_names") == []
    assert bad.paths("create_media") == []
    assert bad.paths("add_knowledge") == []
    assert harness.cos_calls == []
    state = harness.state()
    assert set(state) == {f"{DATE}:10001:20001", f"{DATE}:10002:20002"}
    for entry in state.values():
        assert entry["media_id"] is None
        assert entry["fail_count"] == 0
        assert "folder_not_found" in entry["last_error"]
    assert "成功: 0, 失败: 2" in caplog.text

    good = harness.use_fake(FakeIma())
    assert harness.run() == 0
    assert len(good.paths("check_repeated_names")) == 2
    assert len(good.paths("create_media")) == 2
    assert len(good.paths("add_knowledge")) == 2
    state = harness.state()
    for entry in state.values():
        assert entry["media_id"].startswith("mid_synth_")
        assert entry["fail_count"] == 0
        assert entry["last_error"] is None
        assert set(entry) == {
            "mtime",
            "size",
            "media_id",
            "upload_time",
            "fail_count",
            "last_error",
            "last_fail_time",
        }


def test_only_selected_uploaded_same_kb_folder_and_target_verification(harness):
    harness.write_day(
        selected=[("10001", "20001", "合成必读一"), ("10002", "20002", "合成资讯二")],
        references=[("10003", "20003", "参考不传")],
    )
    fake = harness.use_fake(FakeIma())
    assert harness.run() == 0

    assert len(fake.paths("check_repeated_names")) == 2
    assert len(fake.paths("create_media")) == 2
    assert len(fake.paths("add_knowledge")) == 2
    assert len(harness.cos_calls) == 2
    for body in fake.bodies("check_repeated_names"):
        assert body["knowledge_base_id"] == KB_ID
        assert body["folder_id"] == FOLDER_ID
    for body in fake.bodies("add_knowledge"):
        assert body["knowledge_base_id"] == KB_ID
        assert body["folder_id"] == FOLDER_ID
        assert body["title"].startswith("[价值日报] [")
    assert not any("10003" in str(body) for body in fake.bodies("check_repeated_names"))
    # 登记前对目标夹完整分页复核
    verify_calls = [
        b for b in fake.bodies("get_knowledge_list") if b.get("folder_id") == FOLDER_ID
    ]
    assert len(verify_calls) == 2
    state = harness.state()
    assert set(state) == {f"{DATE}:10001:20001", f"{DATE}:10002:20002"}
    for entry in state.values():
        assert set(entry) == {
            "mtime",
            "size",
            "media_id",
            "upload_time",
            "fail_count",
            "last_error",
            "last_fail_time",
        }


@pytest.mark.parametrize(
    "fake_kwargs,expected_reason",
    [
        ({"check_error": RuntimeError("network down")}, "duplicate_check_error"),
        (
            {"check_response": {"code": 110001, "msg": "denied"}},
            "duplicate_check_failed",
        ),
        ({"check_response": {"code": 0, "data": {}}}, "duplicate_check_incomplete"),
        (
            {
                "check_response": {
                    "code": 0,
                    "data": {"results": [{"is_repeated": True}]},
                }
            },
            "duplicate_found",
        ),
    ],
)
def test_check_failure_aborts_without_create_cos_add(
    harness, fake_kwargs, expected_reason
):
    harness.write_day(selected=[("10001", "20001", "查重失败测试")])
    fake = harness.use_fake(FakeIma(**fake_kwargs))
    assert harness.run() == 1
    assert len(fake.paths("check_repeated_names")) == 1
    assert fake.paths("create_media") == []
    assert fake.paths("add_knowledge") == []
    assert harness.cos_calls == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 1
    assert expected_reason in entry["last_error"]


def test_create_ambiguous_receipt_no_blind_retry_and_no_name_only_claim(harness):
    harness.write_day(selected=[("10001", "20001", "回执不明测试")])
    upload_title = "[价值日报] [10001] 回执不明测试"

    fp = harness.use_fake(FakeIma(create_error=RuntimeError("network down")))
    assert harness.run() == 1
    assert len(fp.paths("create_media")) == 1
    assert fp.paths("add_knowledge") == []
    assert len(harness.cos_calls) == 0
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=|")
    assert "create_media_error" in entry["last_error"]

    # 第二次：只做只读对账，不因名称暂未出现就盲传
    fp2 = harness.use_fake(FakeIma())
    assert harness.run() == 1
    assert fp2.paths("check_repeated_names") == []
    assert fp2.paths("create_media") == []
    assert fp2.paths("add_knowledge") == []
    assert harness.cos_calls == []
    assert any(
        b.get("folder_id") == FOLDER_ID for b in fp2.bodies("get_knowledge_list")
    )
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] is None
    assert entry2["last_error"].startswith("ambiguous_receipt|media_id=|")

    # 第三次：远端出现同名但无本机同事件凭证 -> 不认领成功、不覆盖不重传
    fp3 = harness.use_fake(
        FakeIma(
            folder_items=[
                _folder_item(
                    title=upload_title,
                    media_id="mid_other_event",
                    media_type=13,
                    parent_folder_id=FOLDER_ID,
                )
            ]
        )
    )
    assert harness.run() == 1
    assert fp3.paths("check_repeated_names") == []
    assert fp3.paths("create_media") == []
    assert fp3.paths("add_knowledge") == []
    entry3 = harness.state()[f"{DATE}:10001:20001"]
    assert entry3["media_id"] is None
    assert entry3["last_error"].startswith("ambiguous_receipt|media_id=|")


def test_add_ambiguous_with_media_id_reconciles_only_exact_same_event(harness):
    harness.write_day(selected=[("10001", "20001", "添加回执不明")])
    first = harness.use_fake(
        FakeIma(
            add_error=RuntimeError("add timeout"),
            add_behavior="raise_after_add",
        )
    )
    assert harness.run() == 1
    assert len(first.paths("create_media")) == 1
    assert len(first.paths("add_knowledge")) == 1
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    media_id = first.created_media_ids[0]

    # 第二次：同事件 media_id 在目标夹完整复核通过 -> 恢复成功，不重传
    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    assert harness.run() == 0
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before  # 未再次 COS 上传
    assert any(
        b.get("folder_id") == FOLDER_ID for b in second.bodies("get_knowledge_list")
    )
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] == media_id
    assert entry2["fail_count"] == 0
    assert entry2["last_error"] is None


def test_verify_failure_after_add_does_not_mark_success_or_blind_retry(harness):
    harness.write_day(selected=[("10001", "20001", "登记前复核失败")])

    def wrong_parent(items):
        for it in items:
            it["parent_folder_id"] = "folder_wrong"
        return items

    first = harness.use_fake(FakeIma(folder_transform=wrong_parent))
    assert harness.run() == 1
    assert len(first.paths("check_repeated_names")) == 1
    assert len(first.paths("create_media")) == 1
    assert len(first.paths("add_knowledge")) == 1
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "verify_failed:parent_folder_mismatch" in entry["last_error"]

    # 第二次优先只读对账，仍无合法凭据时不盲传
    second = harness.use_fake(FakeIma(folder_transform=wrong_parent))
    assert harness.run() == 1
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert harness.state()[f"{DATE}:10001:20001"]["media_id"] is None


def test_duplicate_title_in_target_folder_fails_verify(harness):
    harness.write_day(selected=[("10001", "20001", "重复标题核验")])

    def duplicate(items):
        if items:
            extra = dict(items[0])
            extra["media_id"] = "mid_concurrent_dup"
            items.append(extra)
        return items

    fake = harness.use_fake(FakeIma(folder_transform=duplicate))
    assert harness.run() == 1
    assert len(fake.paths("create_media")) == 1
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert "verify_failed:media_ambiguous" in entry["last_error"] or (
        "verify_failed:duplicate_title_in_folder" in entry["last_error"]
    )


def test_cos_failure_aborts_before_add_and_marks_ambiguous(harness):
    harness.write_day(selected=[("10001", "20001", "COS失败中止")])
    fake = harness.use_fake(FakeIma())
    harness.monkeypatch.setattr(
        ima_kb_uploader.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="upload failed"
        ),
    )
    assert harness.run() == 1
    assert len(fake.paths("check_repeated_names")) == 1
    assert len(fake.paths("create_media")) == 1
    assert fake.paths("add_knowledge") == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "cos_upload_failed" in entry["last_error"]


def test_old_ledger_media_id_skipped_as_history_not_claimed_in_target_folder(harness):
    harness.write_day(selected=[("10001", "20001", "历史存量跳过")])
    raw = harness.raw_path("10001", "20001")
    stat = raw.stat()
    key = f"{DATE}:10001:20001"
    old_entry = {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "media_id": "mid_history_legacy",
        "upload_time": "2026-12-25T08:00:00+08:00",
        "fail_count": 0,
        "last_error": None,
        "last_fail_time": None,
    }
    harness.state_file.write_text(
        json.dumps({key: old_entry}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    fake = harness.use_fake(FakeIma())
    assert harness.run() == 0
    assert fake.calls == []
    assert harness.cos_calls == []
    assert harness.state()[key] == old_entry


def test_repeated_run_is_idempotent_no_duplicate_upload(harness):
    harness.write_day(selected=[("10001", "20001", "重复执行幂等")])
    fake = harness.use_fake(FakeIma())
    assert harness.run() == 0
    first_calls = len(fake.calls)
    first_cos = len(harness.cos_calls)
    first_state = harness.state()
    assert first_state[f"{DATE}:10001:20001"]["media_id"] == "mid_synth_001"

    assert harness.run() == 0
    assert len(fake.calls) == first_calls
    assert len(harness.cos_calls) == first_cos
    assert harness.state() == first_state


def test_definitive_create_failure_records_fail_and_retry_succeeds(harness):
    harness.write_day(selected=[("10001", "20001", "明确失败后重试")])
    bad = harness.use_fake(
        FakeIma(create_response={"code": 110001, "msg": "create rejected"})
    )
    assert harness.run() == 1
    assert len(bad.paths("check_repeated_names")) == 1
    assert len(bad.paths("create_media")) == 1
    assert bad.paths("add_knowledge") == []
    assert harness.cos_calls == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 1
    assert "create_media_failed" in entry["last_error"]
    assert not entry["last_error"].startswith("ambiguous_receipt|")

    good = harness.use_fake(FakeIma())
    assert harness.run() == 0
    assert len(good.paths("create_media")) == 1
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] == "mid_synth_001"
    assert entry2["fail_count"] == 0
    assert entry2["last_error"] is None


def test_verify_target_folder_paginates_across_all_pages(harness):
    harness.write_day(selected=[("10001", "20001", "分页复核")])
    upload_title = "[价值日报] [10001] 分页复核"
    pages = [
        _root_page(
            [
                _folder_item(
                    title="其他文档",
                    media_id="mid_other",
                    media_type=13,
                    parent_folder_id=FOLDER_ID,
                )
            ],
            is_end=False,
            next_cursor="folder_p2",
        ),
        _root_page(
            [
                _folder_item(
                    title=upload_title,
                    media_id="mid_synth_001",
                    media_type=13,
                    parent_folder_id=FOLDER_ID,
                )
            ],
            is_end=True,
        ),
    ]
    fake = harness.use_fake(FakeIma(folder_pages=pages))
    assert harness.run() == 0
    folder_bodies = [
        b for b in fake.bodies("get_knowledge_list") if b.get("folder_id") == FOLDER_ID
    ]
    assert [b["cursor"] for b in folder_bodies] == ["", "folder_p2"]
    assert harness.state()[f"{DATE}:10001:20001"]["media_id"] == "mid_synth_001"


def test_verify_target_folder_pagination_incomplete_fails_closed(harness):
    harness.write_day(selected=[("10001", "20001", "分页不完整")])
    upload_title = "[价值日报] [10001] 分页不完整"
    pages = [
        _root_page(
            [
                _folder_item(
                    title=upload_title,
                    media_id="mid_synth_001",
                    media_type=13,
                    parent_folder_id=FOLDER_ID,
                )
            ],
            is_end=False,
            next_cursor="",
        )
    ]
    fake = harness.use_fake(FakeIma(folder_pages=pages))
    assert harness.run() == 1
    assert len(fake.paths("create_media")) == 1
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert "verify_failed" in entry["last_error"]
    assert "list_pagination_incomplete" in entry["last_error"]


def test_sync_ima_api_normalizes_paths_without_retry(monkeypatch):
    calls = []

    def fake_api_once(path, body, timeout=30):
        calls.append((path, body, timeout))
        return {"code": 0}

    monkeypatch.setattr(ima_kb_uploader, "_api_once", fake_api_once)
    assert sync_mod._ima_api("search_knowledge_base", {"a": 1}, timeout=10) == {
        "code": 0
    }
    assert sync_mod._ima_api(
        "/openapi/wiki/v1/check_repeated_names", {"b": 2}, timeout=30
    ) == {"code": 0}
    assert calls == [
        ("/openapi/wiki/v1/search_knowledge_base", {"a": 1}, 10),
        ("/openapi/wiki/v1/check_repeated_names", {"b": 2}, 30),
    ]


def test_create_missing_code_marks_ambiguous_and_no_blind_retry(harness):
    harness.write_day(selected=[("10001", "20001", "缺 code 回执")])
    first = harness.use_fake(FakeIma(create_response={}))
    assert harness.run() == 1
    assert len(first.paths("check_repeated_names")) == 1
    assert len(first.paths("create_media")) == 1
    assert first.paths("add_knowledge") == []
    assert harness.cos_calls == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=|")
    assert "create_media_invalid" in entry["last_error"]

    second = harness.use_fake(FakeIma())
    assert harness.run() == 1
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert harness.state()[f"{DATE}:10001:20001"]["media_id"] is None


def test_post_upload_verify_exception_preserves_media_id_and_recovers(
    harness, monkeypatch
):
    harness.write_day(selected=[("10001", "20001", "验收普通异常")])
    first = harness.use_fake(FakeIma())
    orig_verify = sync_mod.verify_uploaded_article

    def boom(*args, **kwargs):
        raise RuntimeError("verify boom")

    monkeypatch.setattr(sync_mod, "verify_uploaded_article", boom)
    assert harness.run() == 1
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "post_write_error" in entry["last_error"]

    monkeypatch.setattr(sync_mod, "verify_uploaded_article", orig_verify)
    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    assert harness.run() == 0
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] == "mid_synth_001"
    assert entry2["last_error"] is None


def test_post_upload_ledger_exception_preserves_marker_and_recovers(
    harness, monkeypatch, caplog
):
    harness.write_day(selected=[("10001", "20001", "落账普通异常")])
    first = harness.use_fake(FakeIma())
    orig_save = sync_mod.save_sync_state

    def flaky_save(state):
        if any(
            isinstance(v, dict) and v.get("media_id") and not v.get("last_error")
            for v in state.values()
        ):
            raise OSError("disk full")
        return orig_save(state)

    monkeypatch.setattr(sync_mod, "save_sync_state", flaky_save)
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 1
    assert "同步完成！成功: 0, 失败: 1, 跳过(永久失败): 0" in caplog.text
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "post_write_error" in entry["last_error"]

    monkeypatch.setattr(sync_mod, "save_sync_state", orig_save)
    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    assert harness.run() == 0
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] == "mid_synth_001"


def test_prewrite_marker_save_failure_restores_memory_and_never_uploads(
    harness, monkeypatch, caplog
):
    harness.write_day(selected=[("10001", "20001", "写前标记保存失败")])
    fake = harness.use_fake(FakeIma())
    orig_save = sync_mod.save_sync_state

    def fail_marker_save(state):
        if any(
            isinstance(v, dict) and "upload_started" in str(v.get("last_error", ""))
            for v in state.values()
        ):
            raise OSError("disk full")
        return orig_save(state)

    monkeypatch.setattr(sync_mod, "save_sync_state", fail_marker_save)
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 1
    assert fake.paths("check_repeated_names") == []
    assert fake.paths("create_media") == []
    assert fake.paths("add_knowledge") == []
    assert harness.cos_calls == []
    saved = harness.state()
    assert f"{DATE}:10001:20001" not in saved
    assert "upload_started" not in harness.state_file.read_text(encoding="utf-8")
    assert "成功: 0, 失败: 1, 跳过(永久失败): 0" in caplog.text


def test_local_validation_error_before_request_is_not_no_id_pending(
    harness, monkeypatch
):
    harness.write_day(selected=[("10001", "20001", "本地校验失败")])
    fake = harness.use_fake(FakeIma())

    def local_fail(*args, **kwargs):
        raise ValueError("空文件: local validation")

    monkeypatch.setattr(sync_mod, "upload_file_strict", local_fail)
    assert harness.run() == 1
    assert fake.paths("check_repeated_names") == []
    assert fake.paths("create_media") == []
    assert fake.paths("add_knowledge") == []
    assert harness.cos_calls == []
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 1
    assert not entry["last_error"].startswith("ambiguous_receipt|")
    assert "空文件" in entry["last_error"]


def test_reconciliation_save_failure_keeps_pending_and_emits_summary(
    harness, monkeypatch, caplog
):
    harness.write_day(selected=[("10001", "20001", "对账落盘异常")])
    first = harness.use_fake(
        FakeIma(
            add_error=RuntimeError("add timeout"),
            add_behavior="raise_after_add",
        )
    )
    assert harness.run() == 1
    assert first.paths("add_knowledge")
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    orig_save = sync_mod.save_sync_state

    def fail_success_save(state):
        if any(
            isinstance(v, dict) and v.get("media_id") and not v.get("last_error")
            for v in state.values()
        ):
            raise OSError("disk full")
        return orig_save(state)

    monkeypatch.setattr(sync_mod, "save_sync_state", fail_success_save)
    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 1
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] is None
    assert entry2["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "成功: 0, 失败: 1, 跳过(永久失败): 0" in caplog.text


@pytest.mark.parametrize(
    "bad_content",
    [
        '{"2026-12-26:10001:20001": {"mtime": 1, "size": 2',
        "",
        "[]",
        '{"2026-12-26:10001:20001": []}',
        '{"2026-12-26:10001:20001": {}}',
    ],
)
def test_corrupt_or_truncated_ledger_fails_closed_without_upload(
    harness, caplog, bad_content
):
    harness.write_day(selected=[("10001", "20001", "坏账兜底")])
    harness.state_file.write_text(bad_content, encoding="utf-8")
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 1
    assert fake.calls == []
    assert harness.cos_calls == []
    assert harness.state_file.read_text(encoding="utf-8") == bad_content
    assert "同步完成！成功: 0, 失败: 0, 跳过(永久失败): 0" in caplog.text


def test_save_sync_state_atomic_keeps_old_file_on_replace_failure(harness, monkeypatch):
    old = {
        f"{DATE}:10001:20001": {
            "mtime": 1.0,
            "size": 100,
            "media_id": "mid_old",
            "upload_time": "2026-12-26T08:00:00+08:00",
            "fail_count": 0,
            "last_error": None,
            "last_fail_time": None,
        }
    }
    harness.state_file.write_text(
        json.dumps(old, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    def fail_replace(src, dst):
        raise OSError("crash before replace")

    monkeypatch.setattr(sync_mod.os, "replace", fail_replace)
    with pytest.raises(OSError, match="crash before replace"):
        sync_mod.save_sync_state({"new_key": {"fail_count": 0}})
    assert json.loads(harness.state_file.read_text(encoding="utf-8")) == old
    assert list(harness.data_dir.glob(f".{harness.state_file.name}.*.tmp")) == []


def test_interrupt_during_upload_keeps_prewrite_marker_no_duplicate_retry(harness):
    harness.write_day(selected=[("10001", "20001", "上传中断恢复")])
    first = harness.use_fake(
        FakeIma(
            add_error=KeyboardInterrupt(),
            add_behavior="raise_after_add",
        )
    )
    with pytest.raises(KeyboardInterrupt):
        harness.run()
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=|")
    assert "upload_started" in entry["last_error"]
    assert len(first.paths("add_knowledge")) == 1
    assert len(first.folder_items) == 1

    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    assert harness.run() == 1
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] is None
    assert entry2["last_error"].startswith("ambiguous_receipt|media_id=|")


def test_interrupt_after_upload_return_persists_media_id_and_recovers(
    harness, monkeypatch
):
    harness.write_day(selected=[("10001", "20001", "拿号后中断恢复")])
    first = harness.use_fake(FakeIma())
    orig_verify = sync_mod.verify_uploaded_article

    def interrupt_verify(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(sync_mod, "verify_uploaded_article", interrupt_verify)
    with pytest.raises(KeyboardInterrupt):
        harness.run()
    entry = harness.state()[f"{DATE}:10001:20001"]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "post_upload_verify_pending" in entry["last_error"]

    monkeypatch.setattr(sync_mod, "verify_uploaded_article", orig_verify)
    second = harness.use_fake(FakeIma(folder_items=first.folder_items))
    cos_before = len(harness.cos_calls)
    assert harness.run() == 0
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(harness.cos_calls) == cos_before
    entry2 = harness.state()[f"{DATE}:10001:20001"]
    assert entry2["media_id"] == "mid_synth_001"
    assert entry2["last_error"] is None


def test_empty_run_paths_emit_uniform_summary(harness, caplog):
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run(date="2026-12-27") == 0
    assert "同步完成！成功: 0, 失败: 0, 跳过(永久失败): 0" in caplog.text
    assert fake.calls == []

    caplog.clear()
    harness.write_day(selected=[])
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    assert "同步完成！成功: 0, 失败: 0, 跳过(永久失败): 0" in caplog.text
    assert fake.calls == []

    caplog.clear()
    harness.write_day(selected=[("10001", "20001", "空跑摘要")])
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    assert "同步完成！成功: 0, 失败: 0, 跳过(永久失败): 0" in caplog.text


def _historical_entry(raw: Path, media_id: str = "mid_history_keep") -> dict:
    stat = raw.stat()
    return {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "media_id": media_id,
        "upload_time": "2026-12-25T08:00:00+08:00",
        "fail_count": 0,
        "last_error": None,
        "last_fail_time": None,
    }


def test_historical_media_id_size_change_skips_preserves_record_zero_writes(
    harness, caplog
):
    harness.write_day(selected=[("10001", "20001", "历史键size变化")])
    raw = harness.raw_path("10001", "20001")
    old_entry = _historical_entry(raw)
    key = f"{DATE}:10001:20001"
    harness.state_file.write_text(
        json.dumps({key: old_entry}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    raw.write_text(raw.read_text(encoding="utf-8") + "追加内容" * 30, encoding="utf-8")
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    assert fake.calls == []
    assert harness.cos_calls == []
    assert harness.state()[key] == old_entry
    assert "保留原记录" in caplog.text
    assert "同步完成！成功: 0, 失败: 0, 跳过(永久失败): 0" in caplog.text


def test_historical_media_id_mtime_only_change_skips_preserves_record_zero_writes(
    harness, caplog
):
    harness.write_day(selected=[("10001", "20001", "历史键仅mtime变化")])
    raw = harness.raw_path("10001", "20001")
    stat = raw.stat()
    old_entry = _historical_entry(raw)
    key = f"{DATE}:10001:20001"
    harness.state_file.write_text(
        json.dumps({key: old_entry}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.utime(raw, (stat.st_atime, stat.st_mtime + 10))
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    assert fake.calls == []
    assert harness.cos_calls == []
    assert harness.state()[key] == old_entry
    assert "保留原记录" in caplog.text


def test_mixed_batch_new_upload_does_not_modify_historical_record(harness, caplog):
    harness.write_day(
        selected=[
            ("10001", "20001", "历史键变化"),
            ("10002", "20002", "新文章上传"),
        ]
    )
    raw_old = harness.raw_path("10001", "20001")
    old_entry = _historical_entry(raw_old)
    old_key = f"{DATE}:10001:20001"
    new_key = f"{DATE}:10002:20002"
    harness.state_file.write_text(
        json.dumps({old_key: old_entry}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    raw_old.write_text(
        raw_old.read_text(encoding="utf-8") + "内容变化追加" * 20, encoding="utf-8"
    )
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    state = harness.state()
    assert state[old_key] == old_entry
    assert state[new_key]["media_id"].startswith("mid_synth_")
    assert len(fake.paths("check_repeated_names")) == 1
    assert len(fake.paths("create_media")) == 1
    assert len(fake.paths("add_knowledge")) == 1
    assert len(harness.cos_calls) == 1
    all_bodies = " ".join(
        str(b)
        for p in ("check_repeated_names", "create_media", "add_knowledge")
        for b in fake.bodies(p)
    )
    assert "新文章上传" in all_bodies
    assert "历史键变化" not in all_bodies
    assert "保留原记录" in caplog.text


def test_cos_success_then_temp_disappears_ambiguous_with_id_no_duplicate_create_cos(
    harness,
):
    harness.write_day(selected=[("10001", "20001", "COS后临时文件消失")])
    key = f"{DATE}:10001:20001"
    fake = harness.use_fake(FakeIma())
    cos_runs = []

    def disappearing_run(cmd, **kwargs):
        cos_runs.append(cmd)
        idx = cmd.index("--file") + 1
        Path(cmd[idx]).unlink(missing_ok=True)
        return SimpleNamespace(returncode=0, stdout="Upload successful", stderr="")

    harness.monkeypatch.setattr(ima_kb_uploader.subprocess, "run", disappearing_run)
    assert harness.run() == 1
    assert len(cos_runs) == 1
    assert len(fake.paths("check_repeated_names")) == 1
    assert len(fake.paths("create_media")) == 1
    assert fake.paths("add_knowledge") == []
    entry = harness.state()[key]
    assert entry["media_id"] is None
    assert entry["fail_count"] == 0
    assert entry["last_error"].startswith("ambiguous_receipt|media_id=mid_synth_001|")
    assert "add_prepare_error" in entry["last_error"]

    second = harness.use_fake(FakeIma())
    assert harness.run() == 1
    assert second.paths("check_repeated_names") == []
    assert second.paths("create_media") == []
    assert second.paths("add_knowledge") == []
    assert len(cos_runs) == 1
    assert harness.state()[key]["media_id"] is None


def test_legacy_entry_missing_fail_count_not_mutated_on_load_or_mixed_save(
    harness, caplog
):
    harness.write_day(
        selected=[
            ("10001", "20001", "缺字段历史键"),
            ("10002", "20002", "同批新文章"),
        ]
    )
    raw_old = harness.raw_path("10001", "20001")
    stat = raw_old.stat()
    old_key = f"{DATE}:10001:20001"
    new_key = f"{DATE}:10002:20002"
    old_entry = {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "media_id": "mid_history_without_fail_count",
        "upload_time": "2026-12-25T08:00:00+08:00",
        "last_error": None,
        "last_fail_time": None,
    }
    harness.state_file.write_text(
        json.dumps({old_key: old_entry}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    loaded = sync_mod.load_sync_state()
    assert loaded[old_key] == old_entry
    assert "fail_count" not in loaded[old_key]

    raw_old.write_text(
        raw_old.read_text(encoding="utf-8") + "旧文内容变化" * 20, encoding="utf-8"
    )
    fake = harness.use_fake(FakeIma())
    with caplog.at_level(logging.INFO, logger=sync_mod.logger.name):
        assert harness.run() == 0
    state = harness.state()
    assert state[old_key] == old_entry
    assert "fail_count" not in state[old_key]
    assert state[new_key]["media_id"].startswith("mid_synth_")
    assert len(fake.paths("check_repeated_names")) == 1
    assert len(fake.paths("create_media")) == 1
    assert len(fake.paths("add_knowledge")) == 1
    assert len(harness.cos_calls) == 1
    all_bodies = " ".join(
        str(b)
        for p in ("check_repeated_names", "create_media", "add_knowledge")
        for b in fake.bodies(p)
    )
    assert "同批新文章" in all_bodies
    assert "缺字段历史键" not in all_bodies
    assert "保留原记录" in caplog.text


def test_health_check_compatible_with_ledger(harness):
    harness.monkeypatch.setattr(check_daily_health, "STATE", harness.state_file)
    harness.write_day(selected=[("10001", "20001", "健康检查兼容")])
    good = harness.use_fake(FakeIma())
    assert harness.run() == 0
    ok, msg = check_daily_health.check_uploads(DATE)
    assert ok is True
    assert "1/1 篇已入库" in msg

    harness.monkeypatch.setenv("XQ_IMA_KB_ID", "kb_conflict")
    harness.state_file.unlink()
    harness.use_fake(FakeIma())
    assert harness.run() == 1
    assert good.paths("add_knowledge")
    ok2, msg2 = check_daily_health.check_uploads(DATE)
    assert ok2 is False
    assert "未入库" in msg2
