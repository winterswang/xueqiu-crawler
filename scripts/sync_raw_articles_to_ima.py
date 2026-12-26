#!/usr/bin/env python3
"""
每日同步雪球「日报入选文章」到 IMA「雪球内容数据」知识库的「原始内容」文件夹。

- 只同步日报中分类为 🔴必读/🟡值得关注/📰市场资讯 的文章，
  🔵参考（短文/无营养）不入选，未出现在日报里的也不同步。
- 目标库与文件夹均按名称完整分页、精确唯一解析，禁止硬编码 ID 与根目录兜底。
- 严格上传调用 `upload_file_strict`：查重显式成功才允许创建；写请求不自动重试；
  失败/回执不明立即中止，不盲传、不按同名认领。
- 登记（写台账）前对同一 KB / 同一非空文件夹完整分页复核同一 media_id 与标题、
  类型、父级，确认是本次上传凭据后才写入 `media_id`。
- 台账保持既有 7 字段格式；旧账已有 media_id 只作历史跳过，不宣称已在目标夹。
- 增量同步：记录已上传文件的路径+大小+mtime，不重复上传；中断后可安全续传。
"""

import sys
import os
import json
import shutil
import hashlib
import tempfile
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta

# Add xueqiu-analyzer-skill to path for ima_kb_uploader
# 兄弟目录推导（远程 /root/code 与本地 ~/code/claude_code 同构）；
# 目录不存在时无害——回退到 venv 里 pip install -e 的包
sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parent.parent.parent / 'xueqiu-analyzer-skill' / 'src'
    ),
)
from xueqiu_analyzer import ima_kb_uploader
from xueqiu_analyzer.ima_kb_uploader import StrictUploadError, upload_file_strict

# Add scripts to path for parse_daily_report
sys.path.insert(0, str(Path(__file__).resolve().parent))
from parse_daily_report import extract_selected_articles, find_raw_article_path

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S',
)
logger = logging.getLogger(__name__)

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
SYNC_STATE_FILE = DATA_DIR / ".ima_raw_sync_state.json"
KB_NAME = "雪球内容数据"
TARGET_FOLDER_NAME = "原始内容"
DEFAULT_KB_TITLE_PREFIX = "[价值日报] "
MEDIA_TYPE_TXT = 13
MEDIA_TYPE_FOLDER = 99
MAX_PAGES = 100
MAX_RETRIES = 5
AMBIGUOUS_PREFIX = "ambiguous_receipt"


def _ima_api(path: str, body: dict, timeout: int = 30) -> dict:
    """严格同步专用 IMA API 调用（单次，不自动重试）。"""
    if not path.startswith("/"):
        path = f"/openapi/wiki/v1/{path}"
    return ima_kb_uploader._api_once(path, body, timeout=timeout)


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat()


def get_kb_title_prefix() -> str:
    """读取 IMA KB 上传标题前缀（W-03）。

    区分「未设置」（走默认 ``[价值日报] ``）与「显式置空 ``""``」（回退无前缀）。
    """
    return os.environ.get("XQ_KB_TITLE_PREFIX", DEFAULT_KB_TITLE_PREFIX)


def build_upload_title(
    user_id: str,
    title: str,
    prefix: str | None = None,
) -> str:
    """构造上传到 IMA 知识库的文档标题，支持通过 XQ_KB_TITLE_PREFIX 开关/回退。"""
    active_prefix = get_kb_title_prefix() if prefix is None else prefix
    clean_title = title
    if active_prefix and clean_title.startswith(active_prefix):
        clean_title = clean_title[len(active_prefix) :]
    base = f"[{user_id}] {clean_title}"
    return f"{active_prefix}{base}" if active_prefix else base


class SyncStateError(RuntimeError):
    """同步台账损坏/不可解析（fail-closed，绝不当作空台账继续上传）。"""


def load_sync_state() -> dict:
    """加载已上传状态：{file_path: {mtime, size, media_id, upload_time, fail_count, last_error, last_fail_time}}

    台账存在但损坏/截断/结构异常时抛出 SyncStateError（fail-closed），
    绝不静默返回空 dict 导致重新上传或覆盖台账。
    """
    if not SYNC_STATE_FILE.exists():
        return {}
    try:
        with open(SYNC_STATE_FILE, 'r', encoding='utf-8') as f:
            state = json.load(f)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as e:
        raise SyncStateError(f"台账损坏或不可读: {e}") from e
    if not isinstance(state, dict):
        raise SyncStateError("台账顶层不是 JSON 对象")
    for key, entry in state.items():
        if not isinstance(entry, dict) or not entry:
            raise SyncStateError(f"台账条目格式异常: {key}")
        if not {"mtime", "size", "media_id"}.issubset(entry):
            raise SyncStateError(f"台账条目缺少核心字段: {key}")
        # 不在读取时补写字段：保留旧记录逐字段原样，读取统一用 .get(..., 0) 默认值
    return state


def save_sync_state(state: dict):
    """原子保存同步状态：同目录临时文件 + fsync + os.replace，防截断写。"""
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    parent = SYNC_STATE_FILE.parent
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=parent,
            prefix=f".{SYNC_STATE_FILE.name}.",
            suffix=".tmp",
            delete=False,
        ) as f:
            tmp_path = Path(f.name)
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, SYNC_STATE_FILE)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def get_file_md5(path: Path) -> str:
    """计算文件MD5，用于判断内容是否变化"""
    h = hashlib.md5()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(8192), b''):
            h.update(chunk)
    return h.hexdigest()


def find_article_files() -> list[Path]:
    """[DEPRECATED W32] 查找所有文章md文件（按用户ID目录存储）—— 保留兼容但不再使用"""
    files = []
    for user_dir in DATA_DIR.iterdir():
        if not user_dir.is_dir():
            continue
        # 用户ID是纯数字目录名
        if not user_dir.name.isdigit():
            continue
        for md_file in user_dir.glob("*.md"):
            files.append(md_file)
    return sorted(files)


def find_selected_article_files(
    date_str: str,
    data_dir: Path | None = None,
    report_dir: Path | None = None,
) -> tuple[list[Path], int, int]:
    """[W32 新增] 查找当天日报入选文章的 raw 文件路径。

    自选账号的文章在 `data/<uid>/<post_id>.md`。

    Returns:
        (selected_paths, total_selected, missing_files)
        - selected_paths: 找到的 raw 文件路径列表
        - total_selected: 日报入选总数
        - missing_files: 入选但找不到 raw 的数量
    """
    data_dir = DATA_DIR if data_dir is None else data_dir
    if report_dir is None:
        report_dir = data_dir / "daily_reports"
    selected = extract_selected_articles(date_str, report_dir)
    total = len(selected)
    paths = []
    missing = 0

    for art in selected:
        path = find_raw_article_path(art["user_id"], art["post_id"], data_dir)
        if path is not None:
            paths.append(path)
            continue

        missing += 1
        logger.warning(
            "  ⚠️ 入选文章 raw 找不到: %s/%s (%s)",
            art["user_id"],
            art["post_id"],
            art.get("title", "")[:50],
        )
    return sorted(paths), total, missing


def make_state_key(date_str: str, file_path: Path, data_dir: Path | None = None) -> str:
    """[W32 新增] 生成 state key: date:user_id:post_id

    非 uid/pid 标准形状的路径用相对路径兜底 —— 只需两次生成一致。
    """
    data_dir = DATA_DIR if data_dir is None else data_dir
    try:
        rel = file_path.relative_to(data_dir)
    except ValueError:
        # 不在 data_dir 下（理论上不该发生）：退回绝对路径，保证可生成、可复现
        return f"{date_str}:abs:{file_path}"
    parts = rel.parts  # ('1425236713', '400972632.md')
    if len(parts) == 2 and parts[0].isdigit():
        post_id = parts[1].replace('.md', '')
        return f"{date_str}:{parts[0]}:{post_id}"
    return f"{date_str}:{rel}"


def extract_article_title(md_path: Path) -> str:
    """从md文件提取标题（第一行# 开头的标题）"""
    try:
        with open(md_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line.startswith('# '):
                    title = line[2:].strip()
                    # 标题不能太长，截断
                    if len(title) > 80:
                        title = title[:77] + "..."
                    return title
    except Exception:
        pass
    # 提取失败用文件名
    return md_path.stem


# ── 目标库 / 文件夹解析（按名称完整分页、精确唯一、fail-closed） ─────────────


def resolve_kb_id(
    kb_name: str = KB_NAME,
    api=None,
) -> tuple[str | None, str | None]:
    """按名称通过官方 search_knowledge_base 完整翻页精确唯一解析知识库 ID。

    只用 info_list[].kb_name / kb_id；不使用 get_addable_knowledge_base_list，
    不硬编码 ID、不使用环境变量回退。找不到、重名、分页不完整或异常均返回错误。
    """
    api_fn = api or _ima_api
    cursor = ""
    matches: list[str] = []
    pages = 0
    while True:
        try:
            res = api_fn(
                "search_knowledge_base",
                {"query": kb_name, "cursor": cursor, "limit": 20},
            )
        except Exception as e:
            return None, f"kb_lookup_error: {e}"
        if not isinstance(res, dict) or res.get("code") != 0:
            msg = res.get("msg") if isinstance(res, dict) else ""
            return None, f"kb_lookup_failed: {msg}"
        data = res.get("data")
        if not isinstance(data, dict):
            return None, "kb_lookup_invalid"
        info_list = data.get("info_list")
        if not isinstance(info_list, list):
            return None, "kb_lookup_invalid"
        for item in info_list:
            if not isinstance(item, dict):
                continue
            item_name = item.get("kb_name")
            if item_name is None:
                item_name = item.get("name")
            if item_name != kb_name:
                continue
            kb_id = item.get("kb_id") or item.get("id")
            if isinstance(kb_id, str) and kb_id:
                matches.append(kb_id)
        if data.get("is_end") is True:
            break
        next_cursor = data.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            return None, "kb_pagination_incomplete"
        cursor = next_cursor
        pages += 1
        if pages > MAX_PAGES:
            return None, "kb_pagination_limit"

    unique = list(dict.fromkeys(matches))
    if not unique:
        return None, "kb_not_found"
    if len(unique) > 1:
        return None, "kb_ambiguous"
    return unique[0], None


def check_kb_env(resolved_kb_id: str) -> str | None:
    """校验既有 XQ_IMA_KB_ID 仅作一致性校验，冲突即中止、永不作回退。"""
    env_kb_id = os.environ.get("XQ_IMA_KB_ID", "").strip()
    if not env_kb_id:
        return None
    if env_kb_id != resolved_kb_id:
        return "kb_env_conflict"
    logger.info("XQ_IMA_KB_ID 与按名解析结果一致: %s", resolved_kb_id)
    return None


def resolve_folder_id(
    kb_id: str,
    folder_name: str = TARGET_FOLDER_NAME,
    api=None,
) -> tuple[str | None, str | None]:
    """在 KB 根目录完整翻页按名精确唯一解析文件夹。

    仅匹配 title==folder_name、media_type==99 且 parent_folder_id==kb 的条目；
    缺失、同名歧义、分页不完整/异常均返回错误，调用方必须 fail-closed。
    """
    api_fn = api or _ima_api
    cursor = ""
    matches: list[str] = []
    pages = 0
    while True:
        try:
            res = api_fn(
                "get_knowledge_list",
                {"cursor": cursor, "limit": 50, "knowledge_base_id": kb_id},
            )
        except Exception as e:
            return None, f"folder_list_error: {e}"
        if not isinstance(res, dict) or res.get("code") != 0:
            msg = res.get("msg") if isinstance(res, dict) else ""
            return None, f"folder_list_failed: {msg}"
        data = res.get("data")
        if not isinstance(data, dict):
            return None, "folder_list_invalid"
        items = data.get("knowledge_list")
        if items is None:
            items = data.get("info_list")
        if items is None:
            items = []
        if not isinstance(items, list):
            return None, "folder_list_invalid"
        for item in items:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            if title is None:
                title = item.get("name")
            if title != folder_name:
                continue
            if item.get("media_type") != MEDIA_TYPE_FOLDER:
                continue
            if item.get("parent_folder_id") != kb_id:
                continue
            fid = item.get("media_id") or item.get("folder_id")
            if isinstance(fid, str) and fid:
                matches.append(fid)
        if data.get("is_end") is True:
            break
        next_cursor = data.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            return None, "folder_pagination_incomplete"
        cursor = next_cursor
        pages += 1
        if pages > MAX_PAGES:
            return None, "folder_pagination_limit"

    unique = list(dict.fromkeys(matches))
    if not unique:
        return None, "folder_not_found"
    if len(unique) > 1:
        return None, "folder_ambiguous"
    return unique[0], None


# ── 登记前 / 回执不明对账（只读完整分页，绝不按同名认领） ───────────────────


def _list_folder_items(
    kb_id: str,
    folder_id: str,
    api=None,
) -> tuple[list[dict] | None, str | None]:
    """完整翻页读取目标文件夹全部条目；分页不完整/异常返回错误。"""
    api_fn = api or _ima_api
    cursor = ""
    items: list[dict] = []
    pages = 0
    while True:
        try:
            res = api_fn(
                "get_knowledge_list",
                {
                    "cursor": cursor,
                    "limit": 50,
                    "knowledge_base_id": kb_id,
                    "folder_id": folder_id,
                },
            )
        except Exception as e:
            return None, f"list_error: {e}"
        if not isinstance(res, dict) or res.get("code") != 0:
            msg = res.get("msg") if isinstance(res, dict) else ""
            return None, f"list_failed: {msg}"
        data = res.get("data")
        if not isinstance(data, dict):
            return None, "list_invalid"
        raw_items = data.get("knowledge_list")
        if raw_items is None:
            raw_items = data.get("info_list")
        if raw_items is None:
            raw_items = []
        if not isinstance(raw_items, list):
            return None, "list_invalid"
        items.extend(it for it in raw_items if isinstance(it, dict))
        if data.get("is_end") is True:
            break
        next_cursor = data.get("next_cursor") or ""
        if not next_cursor or next_cursor == cursor:
            return None, "list_pagination_incomplete"
        cursor = next_cursor
        pages += 1
        if pages > MAX_PAGES:
            return None, "list_pagination_limit"
    return items, None


def verify_uploaded_article(
    kb_id: str,
    folder_id: str,
    media_id: str,
    title: str,
    media_type: int = MEDIA_TYPE_TXT,
    api=None,
) -> tuple[bool, str]:
    """登记前复核：同一 KB、同一非空文件夹内存在本次 media_id 且标题/类型/父级一致。

    同名条目不算凭据；目标夹同名多条亦 fail-closed。
    """
    if not media_id:
        return False, "missing_media_id"
    if not folder_id:
        return False, "missing_folder_id"
    items, err = _list_folder_items(kb_id, folder_id, api=api)
    if err:
        return False, f"list_{err}"
    by_id = [
        it for it in items if isinstance(it, dict) and it.get("media_id") == media_id
    ]
    if not by_id:
        return False, "media_not_found_in_folder"
    if len(by_id) > 1:
        return False, "media_ambiguous"
    item = by_id[0]
    item_title = item.get("title")
    if item_title is None:
        item_title = item.get("name")
    if item_title != title:
        return False, "title_mismatch"
    if item.get("parent_folder_id") != folder_id:
        return False, "parent_folder_mismatch"
    if item.get("media_type") != media_type:
        return False, "media_type_mismatch"
    kb_field = item.get("knowledge_base_id")
    if kb_field and kb_field != kb_id:
        return False, "kb_mismatch"
    same_title = [
        it
        for it in items
        if isinstance(it, dict)
        and (it.get("title") if it.get("title") is not None else it.get("name"))
        == title
        and it.get("media_type") == media_type
    ]
    distinct_ids = {it.get("media_id") for it in same_title if it.get("media_id")}
    if len(distinct_ids) > 1:
        return False, "duplicate_title_in_folder"
    return True, "verified"


# ── 台账写入辅助（严格保持 7 字段 schema） ──────────────────────────────────


def _build_success_entry(fpath: Path, media_id: str) -> dict:
    stat = fpath.stat()
    return {
        "mtime": stat.st_mtime,
        "size": stat.st_size,
        "media_id": media_id,
        "upload_time": _now_iso(),
        "fail_count": 0,
        "last_error": None,
        "last_fail_time": None,
    }


def _build_failure_entry(
    fpath: Path,
    old_entry: dict,
    detail: str,
    *,
    ambiguous: bool = False,
    media_id: str = "",
    increment_fail: bool = True,
) -> dict:
    try:
        stat = fpath.stat()
        mtime = stat.st_mtime
        size = stat.st_size
    except OSError:
        mtime = old_entry.get("mtime", 0)
        size = old_entry.get("size", 0)
    fail_count = old_entry.get('fail_count', 0) + (1 if increment_fail else 0)
    if ambiguous:
        last_error = f"{AMBIGUOUS_PREFIX}|media_id={media_id}|{detail}"[:200]
    else:
        last_error = detail[:200]
    return {
        "mtime": mtime,
        "size": size,
        "media_id": None,
        "upload_time": None,
        "fail_count": fail_count,
        "last_error": last_error,
        "last_fail_time": _now_iso(),
    }


def _build_ambiguous_entry(
    fpath: Path,
    old_entry: dict,
    detail: str,
    *,
    media_id: str = "",
) -> dict:
    """写前/写后待核标记（7 字段兼容；绝不增加 fail_count 防误耗重试上限）。"""
    return _build_failure_entry(
        fpath,
        old_entry,
        detail,
        ambiguous=True,
        media_id=media_id,
        increment_fail=False,
    )


def _emit_summary(
    success: int,
    fail: int,
    skip: int,
    *,
    state: dict | None = None,
    permanent_fail: int = 0,
) -> None:
    """统一摘要口径：所有 main 返回路径均输出同一计数格式。"""
    logger.info("=" * 60)
    logger.info(f"同步完成！成功: {success}, 失败: {fail}, 跳过(永久失败): {skip}")
    if state is not None:
        history_count = len([e for e in state.values() if e.get('media_id')])
        logger.info(
            f"台账含 media_id 记录（含历史存量，未核目标夹归属）: {history_count} 篇"
        )
    if permanent_fail > 0:
        logger.info(
            f"永久失败（已重试{MAX_RETRIES}次）: {permanent_fail} 篇，不会再自动重试"
        )


def _parse_ambiguous_marker(entry: dict) -> dict | None:
    """解析待核对账标记；返回 {media_id, detail} 或 None。"""
    raw = entry.get("last_error")
    if not isinstance(raw, str) or not raw.startswith(f"{AMBIGUOUS_PREFIX}|"):
        return None
    parts = raw.split("|", 2)
    media_id = ""
    if len(parts) >= 2 and parts[1].startswith("media_id="):
        media_id = parts[1][len("media_id=") :]
    detail = parts[2] if len(parts) >= 3 else ""
    return {"media_id": media_id, "detail": detail}


def _maybe_sleep_rate_limit(err: str) -> None:
    if '403' in err or '限频' in err or 'rate' in err.lower() or '429' in err:
        logger.warning("检测到限频，等待 60 秒后继续...")
        import time

        time.sleep(60)


def _fail_all_pending_before_write(
    pending: list[tuple[str, Path]], state: dict, reason: str
) -> int:
    """全局解析/配置失败：所有待上传篇目失败留痕，但不消耗重试上限、不发写请求。"""
    logger.error("❌ 目标库/文件夹解析失败，本轮中止（禁止回退根目录）: %s", reason)
    for key, fpath in pending:
        old_entry = state.get(key, {})
        if _parse_ambiguous_marker(old_entry) is not None:
            # 保留原回执不明标记，避免后续误当普通失败而盲传
            continue
        try:
            state[key] = _build_failure_entry(
                fpath, old_entry, reason, increment_fail=False
            )
        except OSError as exc:
            logger.warning("  记录失败状态出错（跳过写入）: %s (%s)", key, exc)
    try:
        save_sync_state(state)
    except Exception as exc:
        logger.error("台账写入失败（继续 fail-closed 返回 1）: %s", exc)
    _emit_summary(0, len(pending), 0)
    return 1


def _reconcile_ambiguous(
    kb_id: str,
    folder_id: str,
    upload_title: str,
    marker: dict,
    *,
    file_unchanged: bool,
    api=None,
) -> tuple[bool, str, str]:
    """回执不明先只读对账；不因名称暂未出现而盲传，不按同名认领。

    Returns:
        (confirmed_success, reason, media_id)
    """
    media_id = marker.get("media_id") or ""
    if not file_unchanged:
        return False, "ambiguous_receipt_file_changed", media_id
    if media_id:
        verified, verify_reason = verify_uploaded_article(
            kb_id, folder_id, media_id, upload_title, api=api
        )
        if verified:
            return True, "verified_by_same_event_media_id", media_id
        return False, f"ambiguous_receipt_unresolved:{verify_reason}", media_id
    items, err = _list_folder_items(kb_id, folder_id, api=api)
    if err:
        return False, f"ambiguous_receipt_reconcile_error:{err}", ""
    same_title = [
        it
        for it in items
        if isinstance(it, dict)
        and (it.get("title") if it.get("title") is not None else it.get("name"))
        == upload_title
    ]
    if same_title:
        return False, "ambiguous_receipt_no_local_credential", ""
    return False, "ambiguous_receipt_absent_no_retry", ""


def main():
    # W32 2026-07-20: 接受可选 --date 参数，默认今天
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--date", default=None, help="日报日期 YYYY-MM-DD（默认今天）")
    args = parser.parse_args()

    target_date = args.date or datetime.now().strftime("%Y-%m-%d")

    logger.info("=" * 60)
    logger.info(
        f"开始同步雪球日报入选文章到 IMA「{KB_NAME}」/{TARGET_FOLDER_NAME} "
        f"(date={target_date})"
    )

    # 加载已上传状态（损坏/截断 fail-closed，不视作空台账）
    try:
        state = load_sync_state()
    except SyncStateError as e:
        logger.error("❌ 同步台账损坏/不可读，拒绝继续（fail-closed）: %s", e)
        _emit_summary(0, 0, 0)
        return 1
    logger.info(f"已上传记录: {len(state)} 篇")

    # 凌晨空跑保护：日报不存在 → 0 上传 0 错误返回
    daily_path = DATA_DIR / "daily_reports" / f"{target_date}.md"
    if not daily_path.exists():
        logger.info(f"⏰ 日报文件不存在 ({daily_path}) —— 凌晨空跑保护，返回 0。")
        _emit_summary(0, 0, 0)
        return 0

    # W32: 改用入选文件列表（不再 find_article_files 全部）
    all_files, total_selected, missing = find_selected_article_files(target_date)
    logger.info(
        f"日报入选: {total_selected} 篇，找到 raw: {len(all_files)} 篇，"
        f"missing: {missing} 篇"
    )

    if not all_files:
        logger.info("✅ 没有入选文章需要同步（可能日报为空或全部 missing）")
        _emit_summary(0, 0, 0)
        return 0

    # 找出待上传的：state key 不在 OR mtime/size 变了
    pending = []
    for f in all_files:
        key = make_state_key(target_date, f)
        try:
            stat = f.stat()
            mtime = stat.st_mtime
            size = stat.st_size
        except OSError as exc:
            # 静默 continue 会让这篇永远进不了知识库还没人知道（2026-10-20 收口）
            logger.warning("  ⚠️ 文件 stat 失败，本轮跳过: %s (%s)", f, exc)
            continue

        if size < 100:  # 跳过太小的空文件/短状态
            logger.warning("  ⚠️ 入选文件过小（%d 字节），不会上传到知识库: %s", size, f)
            continue

        if key in state:
            old = state[key]
            # 已有有效 media_id 的历史键：永不因 size/mtime/版本变化自动重传。
            # 未变化 → 历史跳过；变化 → 告警并跳过，旧记录逐字段保留、绝不改写。
            if old.get("media_id"):
                if old.get("size") == size and abs(old.get("mtime", 0) - mtime) < 1:
                    continue
                logger.warning(
                    "⚠️ 历史已上传键文件 size/mtime 变化，保留原记录并跳过自动重传: %s",
                    key,
                )
                continue
            # 无 media_id：mtime/size 未变且达重试上限（永久失败）→ 跳过；
            # 曾失败且 fail_count < MAX_RETRIES → 重新入队，跨运行安全重试。
            if (
                old.get("size") == size
                and abs(old.get("mtime", 0) - mtime) < 1
                and old.get("fail_count", 0) >= MAX_RETRIES
            ):
                continue
            # 内容变了才需要重新上传（仅限从未取得 media_id 的条目）

        pending.append((key, f))

    logger.info(
        f"待上传: {len(pending)} 篇（已上传/待对账外: {len(all_files) - len(pending)} 篇）"
    )

    if not pending:
        logger.info("✅ 没有新文章需要同步（全部已上传/历史跳过）")
        _emit_summary(0, 0, 0, state=state)
        return 0

    # 按名称唯一解析 KB 与目标文件夹（禁止硬编码 ID、禁止根目录兜底）
    kb_id, kb_err = resolve_kb_id(KB_NAME, api=_ima_api)
    if not kb_id:
        return _fail_all_pending_before_write(pending, state, kb_err or "kb_not_found")
    env_err = check_kb_env(kb_id)
    if env_err:
        return _fail_all_pending_before_write(pending, state, env_err)
    folder_id, folder_err = resolve_folder_id(kb_id, TARGET_FOLDER_NAME, api=_ima_api)
    if not folder_id:
        return _fail_all_pending_before_write(
            pending, state, folder_err or "folder_not_found"
        )
    logger.info(
        "目标解析成功: KB=%s folder=%s(%s)", KB_NAME, TARGET_FOLDER_NAME, folder_id
    )

    success = 0
    fail = 0
    skip = 0

    for i, (key, fpath) in enumerate(pending, 1):
        # 跳过已经重试超过最大次数的永久失败文件
        old_entry = state.get(key, {})
        if old_entry.get('fail_count', 0) >= MAX_RETRIES:
            logger.debug(f"跳过永久失败文件（已重试{MAX_RETRIES}次）: {key}")
            skip += 1
            continue

        # 提取标题：加上 KB 前缀（W-03）与作者ID方便分类检索
        user_id = fpath.parent.name
        title = extract_article_title(fpath)
        upload_title = build_upload_title(user_id, title)

        # 回执不明：先只读对账，绝不自动盲传
        ambiguous_marker = _parse_ambiguous_marker(old_entry)
        if ambiguous_marker is not None:
            try:
                stat_now = fpath.stat()
                file_unchanged = (
                    old_entry.get("size") == stat_now.st_size
                    and abs(old_entry.get("mtime", 0) - stat_now.st_mtime) < 1
                )
            except OSError:
                file_unchanged = False
            confirmed, reason, reconciled_media_id = _reconcile_ambiguous(
                kb_id,
                folder_id,
                upload_title,
                ambiguous_marker,
                file_unchanged=file_unchanged,
                api=_ima_api,
            )
            if confirmed and reconciled_media_id:
                try:
                    state[key] = _build_success_entry(fpath, reconciled_media_id)
                    save_sync_state(state)
                except Exception as save_exc:
                    # 对账成功但落盘失败：恢复待核态，绝不误计成功/崩出主流程
                    state[key] = old_entry
                    fail += 1
                    logger.error(
                        "❌ 回执不明对账成功但落盘异常（保持待核，fail-closed）: %s",
                        save_exc,
                    )
                else:
                    success += 1
                    logger.info(
                        "✅ 回执不明对账确认成功（同一事件 media_id 同夹复核）: %s",
                        key,
                    )
            else:
                fail += 1
                logger.warning("❌ 待核对账未解决，不盲传: %s (%s)", key, reason)
            continue

        # 复制到临时目录（IMA需要.txt后缀识别为纯文本）
        tmp_dir = tempfile.TemporaryDirectory(prefix="xq_raw_sync_")
        tmp_path = Path(tmp_dir.name) / fpath.name.replace('.md', '.txt')

        media_id = ""
        post_write_phase = False
        try:
            shutil.copy2(fpath, tmp_path)

            # 写前先落持久待核标记：进程在任何写后点中断时，下次不会盲传/重复写
            had_old_entry = key in state
            try:
                state[key] = _build_ambiguous_entry(
                    fpath, old_entry, "upload_started", media_id=""
                )
                save_sync_state(state)
            except Exception as e:
                # 清理内存态：写前落盘失败即中止本篇且绝不上传，避免最终保存固化无 ID 待核
                if had_old_entry:
                    state[key] = old_entry
                else:
                    state.pop(key, None)
                logger.error("❌ 写前待核标记落账失败，中止本篇且不上传: %s", e)
                fail += 1
                continue

            logger.info(
                f"[{i}/{len(pending)}] 上传: {fpath.name} → {upload_title[:50]}..."
            )
            post_write_phase = True
            media_id = upload_file_strict(
                str(tmp_path),
                kb_id,
                folder_id,
                title=upload_title,
                api=_ima_api,
            )

            # 拿到本次 media_id 立即持久落账（不丢同事件凭据），再做登记前复核
            state[key] = _build_ambiguous_entry(
                fpath,
                old_entry,
                "post_upload_verify_pending",
                media_id=media_id,
            )
            save_sync_state(state)

            # 登记前复核：同 KB、同非空文件夹、同一 media_id + 标题/类型/父级
            verified, verify_reason = verify_uploaded_article(
                kb_id, folder_id, media_id, upload_title, api=_ima_api
            )
            if not verified:
                state[key] = _build_ambiguous_entry(
                    fpath,
                    old_entry,
                    f"verify_failed:{verify_reason}",
                    media_id=media_id,
                )
                save_sync_state(state)
                fail += 1
                logger.warning(
                    f"❌ 登记前同夹复核失败（不写 media_id，待核）: {verify_reason}"
                )
                continue

            state[key] = _build_success_entry(fpath, media_id)
            save_sync_state(state)
            success += 1
            logger.info(f"✅ ({media_id[:20]}...)")

        except StrictUploadError as e:
            err = str(e)
            logger.warning(f"❌ 严格上传失败: {err[:200]}")
            if e.ambiguous:
                # 可能已产生远端写入：不盲重试，记录同事件可核对账标记
                state[key] = _build_ambiguous_entry(
                    fpath,
                    old_entry,
                    err,
                    media_id=e.media_id or media_id,
                )
            else:
                state[key] = _build_failure_entry(
                    fpath, old_entry, err, ambiguous=False, increment_fail=True
                )
            fail += 1
            try:
                save_sync_state(state)
            except Exception as save_exc:
                logger.error(
                    "台账写入失败（保留写前待核标记，fail-closed）: %s", save_exc
                )
            _maybe_sleep_rate_limit(err)

        except (FileNotFoundError, ValueError) as e:
            err = str(e)
            if post_write_phase and media_id:
                # 已有同事件 media_id：仍按写后异常保留凭据，绝不回退为可重试
                detail = f"post_write_error:{type(e).__name__}: {err}"
                state[key] = _build_ambiguous_entry(
                    fpath, old_entry, detail, media_id=media_id
                )
                fail += 1
                logger.warning(
                    f"❌ 写后异常（不自动重试，保留对账线索）: {detail[:200]}"
                )
                try:
                    save_sync_state(state)
                except Exception as save_exc:
                    logger.error(
                        "台账写入失败（前一次待核标记仍在磁盘，fail-closed）: %s",
                        save_exc,
                    )
            else:
                # 本地校验失败（未发出网络请求）：覆盖写前标记为普通失败，可安全重试
                err_short = err[:200]
                fail_count = old_entry.get('fail_count', 0) + 1
                logger.warning(f"❌ 失败({fail_count}/{MAX_RETRIES}): {err_short}")
                state[key] = _build_failure_entry(
                    fpath, old_entry, err_short, ambiguous=False, increment_fail=True
                )
                fail += 1
                try:
                    save_sync_state(state)
                except Exception as save_exc:
                    logger.error("台账写入失败: %s", save_exc)
                _maybe_sleep_rate_limit(err)

        except Exception as e:
            err = str(e)
            if post_write_phase:
                # 写后普通异常不得回退为可重试：保留 media_id 与对账线索
                detail = f"post_write_error:{type(e).__name__}: {err}"
                state[key] = _build_ambiguous_entry(
                    fpath,
                    old_entry,
                    detail,
                    media_id=media_id,
                )
                fail += 1
                logger.warning(
                    f"❌ 写后异常（不自动重试，保留对账线索）: {detail[:200]}"
                )
                try:
                    save_sync_state(state)
                except Exception as save_exc:
                    logger.error(
                        "台账写入失败（前一次待核标记仍在磁盘，fail-closed）: %s",
                        save_exc,
                    )
            else:
                err_short = err[:200]
                fail_count = old_entry.get('fail_count', 0) + 1
                logger.warning(f"❌ 失败({fail_count}/{MAX_RETRIES}): {err_short}")
                state[key] = _build_failure_entry(
                    fpath, old_entry, err_short, ambiguous=False, increment_fail=True
                )
                fail += 1
                try:
                    save_sync_state(state)
                except Exception as save_exc:
                    logger.error("台账写入失败: %s", save_exc)
                _maybe_sleep_rate_limit(err)

        finally:
            tmp_dir.cleanup()

    # 保存最终状态
    try:
        save_sync_state(state)
    except Exception as exc:
        fail += 1
        logger.error("最终台账写入失败（fail-closed）: %s", exc)

    # 统计永久失败数量
    permanent_fail = sum(
        1 for entry in state.values() if entry.get('fail_count', 0) >= MAX_RETRIES
    )
    _emit_summary(
        success,
        fail,
        skip,
        state=state,
        permanent_fail=permanent_fail,
    )
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
