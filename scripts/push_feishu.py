#!/usr/bin/env python3
"""
日报飞书推送脚本（V2.0 增强）
- 优先读取 `{date}.json` sidecar，缺失回退 `{date}.md`
- 提取 🔴必读列表、统计与覆盖信息
- LLM 生成 3 句话今日热点摘要（max_tokens=1024 + reasoning 回退 + 结构化兜底 + 诊断日志）
- `CARD_V2_ENABLED=1` 或传入 `--card-json` 时输出双载荷 `{date}.card.json`（Card 2.0 + 1.0 回退）
- 原子合并 `hot_mode` 到 `.last_run_meta.json`（影子/非生产目录默认不碰生产 meta）
- 保持 stdout 摘要段输出，兼容旧 wrapper 与回滚路径
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parent))
from feishu_card_v2 import build_card_document, validate_card_document  # noqa: E402
from llm_config import resolve_model  # noqa: E402
from logging_utils import get_logger  # noqa: E402

_logger = get_logger()

PROJECT_DIR = Path(__file__).resolve().parent.parent
REPORT_DIR = PROJECT_DIR / "data" / "daily_reports"
RUN_META_PATH = PROJECT_DIR / "data" / ".last_run_meta.json"
DEBUG_LOG_PATH = PROJECT_DIR / "logs" / "push_feishu_debug.log"

# 飞书 webhook 从环境变量读取，或使用配置文件
FEISHU_WEBHOOK = os.environ.get("FEISHU_WEBHOOK", "")

# 模型 id 走唯一解析入口（config/config.yaml），与 analyzer 同源，
# 避免两边各自维护一个模型名（PROJECT_LOG D-009）
MODEL = resolve_model()

_client = None  # 惰性构造，见 _get_client


def _get_client() -> OpenAI:
    """按需构造 OpenAI 兼容客户端.

    **不在模块导入时构造** —— 没有凭证的环境里 `OpenAI(...)` 会直接抛
    `OpenAIError: Missing credentials`，于是连 `import push_feishu` 都失败
    （2026-10-09 CI 实测：测试文件在收集阶段就报错，而本地因为有 .env 一直没发现）。
    导入一个纯文本处理模块不该要求凭证。
    """
    global _client
    if _client is None:
        _client = OpenAI(
            api_key=os.environ.get(
                "ARK_API_KEY", os.environ.get("MINIMAX_API_KEY", "")
            ),
            base_url=os.environ.get(
                "ARK_CODING_BASE_URL",
                "https://ark.cn-beijing.volces.com/api/coding/v3",
            ),
        )
    return _client


def read_today_report(date: str | None = None, report_dir: Path | None = None) -> str:
    """读取指定日期日报 markdown"""
    if not date:
        date = datetime.now().strftime("%Y-%m-%d")
    base_dir = report_dir or REPORT_DIR
    report_file = base_dir / f"{date}.md"
    if not report_file.exists():
        raise FileNotFoundError(f"日报文件不存在: {report_file}")
    return report_file.read_text(encoding="utf-8")


def load_report_sidecar(
    date: str, report_dir: Path | None = None
) -> dict[str, Any] | None:
    """优先读取 V2 `{date}.json` sidecar；不存在或解析失败返回 None。"""
    base_dir = report_dir or REPORT_DIR
    json_file = base_dir / f"{date}.json"
    if not json_file.exists():
        return None
    try:
        data = json.loads(json_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError) as exc:
        _logger.warning(f"读取 sidecar {json_file} 失败，回退解析 md: {exc}")
        return None


def extract_must_read(report_md: str) -> list[str]:
    """从日报中提取 🔴必读 文章标题列表"""
    must_read = []
    in_must_read = False

    for line in report_md.split("\n"):
        if "### 🔴 必读" in line:
            in_must_read = True
            continue
        if in_must_read and line.startswith("### "):
            break
        if in_must_read and line.startswith("#### "):
            title = line.replace("#### ", "").strip()
            # 去掉开头的数字序号 "1. "
            title = re.sub(r"^\d+\.\s*", "", title)
            if len(title) > 70:
                title = title[:70] + "..."
            must_read.append(title)

    return must_read


def _extract_must_read_items_from_md(report_md: str) -> list[dict[str, str]]:
    """从日报 md 提取必读条目（含标题与作者，供卡片 V2 展示）。"""
    items: list[dict[str, str]] = []
    in_must_read = False
    cur: dict[str, str] | None = None

    for line in report_md.split("\n"):
        if "### 🔴 必读" in line:
            in_must_read = True
            continue
        if in_must_read and line.startswith("### "):
            break
        if not in_must_read:
            continue
        if line.startswith("#### "):
            if cur:
                items.append(cur)
            title = re.sub(r"^\d+\.\s*", "", line.replace("#### ", "").strip())
            cur = {"title": title, "author": "", "summary": ""}
        elif cur is not None:
            m_author = re.search(r"\*\*作者\*\*[:：]\s*([^·\n]+)", line)
            if m_author and not cur["author"]:
                cur["author"] = m_author.group(1).strip()
            m_sum = re.match(r"^\*\*总结\*\*[:：]\s*(.+)", line.strip())
            if m_sum and not cur["summary"]:
                cur["summary"] = m_sum.group(1).strip()
    if cur:
        items.append(cur)
    return items


def _section_body(report_md: str, keyword: str) -> str:
    """取 `### <含 keyword 的标题>` 到下一个 `### ` 之间的正文（不含标题行）。"""
    body: list[str] = []
    capture = False
    for line in report_md.split("\n"):
        if line.startswith("### "):
            capture = keyword in line
            continue
        if capture:
            body.append(line)
    return "\n".join(body).strip()


def _clean_item(text: str) -> str:
    """把条目清成「标题」本身.

    「参考」段是编号列表，条目形如
    `[标题](https://xueqiu.com/...)（作者）` —— 整条喂给模型既占 token 又是噪音
    （2026-10-09 实测：模型面对这种输入直接回了空串）。
    """
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # markdown 链接 → 文字
    text = re.sub(r"（[^）]*）\s*$", "", text)  # 去掉尾部（作者）
    return text.strip()


def _section_items(report_md: str, keyword: str) -> list[str]:
    """取某一段里的条目行（`#### xxx` 或 `1. xxx`），去掉编号/井号前缀。"""
    items = []
    for line in _section_body(report_md, keyword).split("\n"):
        m = re.match(r"^####\s+(.*)$", line) or re.match(r"^\d+\.\s+(.*)$", line)
        if m:
            cleaned = _clean_item(m.group(1))
            if cleaned:
                items.append(cleaned)
    return items


def _extract_article_titles(report_md: str) -> list[str]:
    """报告里可用的文章标题.

    优先「必读 / 值得关注」；两者都空时退到「参考」——
    2026-10-09 实测踩到：当天 3 篇全是参考级，前两段不存在，于是标题列表为空，
    prompt 里放了个空列表，模型回「未收到文章标题。请重新提供内容。」
    （2026-10-05 就是这么把模型错误串当热点发出去的）。
    """
    titles = _section_items(report_md, "必读") + _section_items(report_md, "值得关注")
    if titles:
        return titles[:15]
    return _section_items(report_md, "参考")[:15]


# 模型「没拿到料」时常见的推脱/报错措辞 —— 这些**不能**当成热点推给用户
_LLM_REFUSAL_MARKERS = (
    "未收到",
    "请重新提供",
    "请提供",
    "无法",
    "抱歉",
    "作为AI",
    "作为 AI",
    "不能帮",
    "没有任何",
)
# 「暂无…」这类占位符与 V2 指针行不算有效热点内容
_PLACEHOLDER_MARKERS = ("暂无", "今日无", "无集中", "无核心", "见各篇")


def _looks_usable(text: str) -> bool:
    if len(text) < 10:
        return False
    return not any(marker in text for marker in _LLM_REFUSAL_MARKERS)


def _strip_title_number(title: str) -> str:
    # 过滤纯主题分类小标（如 `🚀 科技/AI/互联网` / `🏦 金融/地产/宏观`）
    if re.match(r"^[🚀🏦📊⚡🏭🌐🔍🚗🏥🛒🏠💰🔥]", title.strip()):
        return ""
    cleaned = re.sub(r"^\d+\.\s*", "", title).strip()
    if len(cleaned) > 30:
        cleaned = cleaned[:29].rstrip() + "…"
    return cleaned


def _format_title_fallback(report_md: str) -> str:
    """V2 结构化兜底模板：`🔴 必读：标题1、标题2；🟡 值得关注：标题3、标题4`（≤120 字）。"""
    must_titles = [
        t
        for raw in _section_items(report_md, "必读")
        if (t := _strip_title_number(raw))
    ][:2]
    worth_titles = [
        t
        for raw in _section_items(report_md, "值得关注")
        if (t := _strip_title_number(raw))
    ][:2]

    parts: list[str] = []
    if must_titles:
        parts.append("🔴 必读：" + "、".join(must_titles))
    if worth_titles:
        parts.append("🟡 值得关注：" + "、".join(worth_titles))
    if not parts:
        return ""
    joined = "；".join(parts)
    if len(joined) > 120:
        joined = joined[:119].rstrip() + "…"
    return joined


def _fallback_topics(report_md: str) -> str:
    """LLM 拿不到可用输出时的兜底.

    1. 优先用 V2 结构化标题模板（`🔴 必读：…；🟡 值得关注：…`），不再整段复制原文。
    2. 无必读/值得关注标题时，回退读取「核心观点 / 风险与机会」有效内容。
    3. 全空或仅占位符时，给出诚实短提示，绝不发空白或模型推脱串。
    """
    title_fallback = _format_title_fallback(report_md)
    if title_fallback:
        return title_fallback

    for keyword in ("核心观点", "风险与机会"):
        body = _section_body(report_md, keyword)
        cleaned = "\n".join(
            line
            for line in body.split("\n")
            if line.strip()
            and not line.lstrip().startswith("#")
            and not any(p in line for p in _PLACEHOLDER_MARKERS)
        ).strip()
        cleaned = re.sub(r"^[-*]\s*", "", cleaned, flags=re.MULTILINE).strip()
        if len(cleaned) >= 10:
            return cleaned.split("\n\n")[0][:200]
    return "今日无值得提炼的热点（当日文章以短帖/图片帖为主）"


def _extract_from_reasoning(reasoning: str) -> str:
    """当 `content` 为空时，尝试从 `reasoning_content` 末段提取可用中文热点总结。"""
    if not reasoning or not reasoning.strip():
        return ""
    # 取最后 3 个非空段落，优先找包含中文且不像思考过程的收尾句
    paragraphs = [
        p.strip() for p in re.split(r"\n{2,}", reasoning.strip()) if p.strip()
    ]
    thinking_prefixes = (
        "让我",
        "首先",
        "接下来",
        "思考",
        "分析如下",
        "好的",
        "用户要求",
        "需要总结",
        "Okay",
        "Let me",
    )
    for para in reversed(paragraphs[-3:]):
        cleaned = re.sub(r"^(?:总结|摘要|最终输出|输出)[:：]\s*", "", para).strip()
        if any(cleaned.startswith(pfx) for pfx in thinking_prefixes):
            continue
        if len(re.findall(r"[\u4e00-\u9fff]", cleaned)) < 10:
            continue
        if _looks_usable(cleaned):
            return cleaned[:220]
    return ""


def _write_debug_log(record: dict[str, Any], debug_log: Path | None = None) -> None:
    """追加一行热点 LLM 诊断日志；单测未显式指定路径时跳过写生产日志。"""
    if debug_log is None:
        if "PYTEST_CURRENT_TEST" in os.environ:
            return
        debug_log = DEBUG_LOG_PATH
    try:
        debug_log.parent.mkdir(parents=True, exist_ok=True)
        with debug_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        _logger.warning(f"写入热点诊断日志失败: {exc}")


def _usage_to_dict(usage: Any) -> dict[str, Any]:
    if usage is None:
        return {}
    if isinstance(usage, dict):
        return usage
    out: dict[str, Any] = {}
    for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
        val = getattr(usage, key, None)
        if val is not None:
            out[key] = val
    return out


def generate_hot_topics_summary_with_meta(
    report_md: str, *, debug_log: Path | None = None
) -> tuple[str, str]:
    """用 LLM 生成今日热点话题 3 句话摘要，并返回 `(summary, hot_mode)`。

    - `max_tokens=1024`, `timeout=45`
    - `content` 为空时尝试从 `reasoning_content` 末段提取
    - 仍不可用时回退 `_fallback_topics`，记 `hot_mode="fallback"`
    - 每次调用写诊断日志到 `logs/push_feishu_debug.log`
    """
    titles = _extract_article_titles(report_md)
    if not titles:
        _logger.warning("热点摘要：报告里没有可用标题，直接走兜底")
        fallback = _fallback_topics(report_md)
        _write_debug_log(
            {
                "ts": datetime.now().isoformat(timespec="seconds"),
                "model": MODEL,
                "finish_reason": "no_titles",
                "content_len": 0,
                "reasoning_len": 0,
                "usage": {},
                "hot_mode": "fallback",
                "raw_preview": "",
            },
            debug_log=debug_log,
        )
        return fallback, "fallback"

    articles_text = "\n".join(f"- {t}" for t in titles)
    prompt = f"""以下是今天雪球价值投资日报的主要文章标题：

{articles_text}

请用3句话总结今天大V们讨论的核心热点话题，每句不超过50字，口语化，直接说重点。不要开场白，直接输出3句话。"""

    finish_reason = None
    content = ""
    reasoning = ""
    usage_dict: dict[str, Any] = {}
    error_str = ""

    try:
        resp = _get_client().chat.completions.create(
            model=MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=1024,
            temperature=0.3,
            timeout=45,
        )
        choice = resp.choices[0]
        finish_reason = getattr(choice, "finish_reason", None)
        msg = choice.message
        content = (getattr(msg, "content", None) or "").strip()
        reasoning = (getattr(msg, "reasoning_content", None) or "").strip()
        usage_dict = _usage_to_dict(getattr(resp, "usage", None))
    except Exception as e:
        error_str = str(e)
        _logger.warning(f"生成热点摘要失败: {e}")

    final_text = ""
    hot_mode = "fallback"
    source_used = "fallback"

    if not error_str and _looks_usable(content):
        final_text = content
        hot_mode = "llm"
        source_used = "content"
    elif not error_str and not content and reasoning:
        extracted = _extract_from_reasoning(reasoning)
        if extracted:
            final_text = extracted
            hot_mode = "llm"
            source_used = "reasoning_content"

    if not final_text:
        if not error_str:
            _logger.warning(f"热点摘要不可用（{content[:50]!r}），走兜底")
        final_text = _fallback_topics(report_md)
        hot_mode = "fallback"

    _write_debug_log(
        {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "model": MODEL,
            "finish_reason": finish_reason or ("error" if error_str else None),
            "content_len": len(content),
            "reasoning_len": len(reasoning),
            "usage": usage_dict,
            "hot_mode": hot_mode,
            "source": source_used,
            "error": error_str[:200] if error_str else "",
            "raw_preview": (content or reasoning)[:200],
        },
        debug_log=debug_log,
    )
    return final_text, hot_mode


def generate_hot_topics_summary(report_md: str) -> str:
    """向后兼容封装：只返回热点摘要文本。"""
    text, _ = generate_hot_topics_summary_with_meta(report_md)
    return text


def send_feishu_card(
    date: str, hot_topics: str, must_read: list, note_url: str, stats: dict
):
    """发送飞书卡片消息（Webhook 旧路径保留兼容）"""
    if not FEISHU_WEBHOOK:
        _logger.warning("未配置 FEISHU_WEBHOOK，跳过飞书推送")
        return False

    elements = [
        {
            "tag": "div",
            "text": {"tag": "lark_md", "content": f"**📰 今日热点**\n{hot_topics}"},
        },
        {"tag": "hr"},
    ]

    if must_read:
        elements.append(
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": "**🔴 必读文章（" + str(len(must_read)) + "篇）**",
                },
            }
        )
        for i, title in enumerate(must_read[:5], 1):
            elements.append(
                {
                    "tag": "div",
                    "text": {"tag": "lark_md", "content": f"{i}. {title[:80]}"},
                }
            )
        elements.append({"tag": "hr"})

    elements.append(
        {
            "tag": "div",
            "text": {
                "tag": "lark_md",
                "content": (
                    f"**📊 统计**\n🔴 必读 {stats['must_read']} 篇 | "
                    f"🟡 值得关注 {stats['worth_reading']} 篇 | "
                    f"📰 市场资讯 {stats['market_news']} 篇"
                ),
            },
        }
    )

    if note_url:
        elements.append(
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {
                            "tag": "plain_text",
                            "content": "📄 查看完整日报 (IMA)",
                        },
                        "type": "primary",
                        "url": note_url,
                    }
                ],
            }
        )

    card = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {
                    "tag": "plain_text",
                    "content": f"📊 价值投资日报 - {date}",
                },
                "template": "blue",
            },
            "elements": elements,
        },
    }

    req = urllib.request.Request(
        FEISHU_WEBHOOK,
        data=json.dumps(card, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            result = json.loads(resp.read().decode("utf-8"))
            if result.get("code") == 0:
                _logger.info("✅ 飞书卡片推送成功")
                return True
            else:
                _logger.error(f"飞书推送失败: {result}")
                return False
    except Exception as e:
        _logger.error(f"飞书请求异常: {e}")
        return False


def extract_stats(report_md: str) -> dict[str, Any]:
    """从日报中提取统计数据与覆盖/截止信息"""
    stats: dict[str, Any] = {
        "must_read": 0,
        "worth_reading": 0,
        "market_news": 0,
        "reference": 0,
        "coverage": "",
        "data_cutoff": "",
        "has_gap": False,
        "gap_detail": "",
    }
    for line in report_md.split("\n"):
        parts = [p.strip() for p in line.split("|")]
        if len(parts) >= 3:
            if "🔴 必读" in parts[1]:
                try:
                    stats["must_read"] = int(parts[2])
                except ValueError:
                    pass
            elif "🟡 值得关注" in parts[1]:
                try:
                    stats["worth_reading"] = int(parts[2])
                except ValueError:
                    pass
            elif "📰 市场资讯" in parts[1]:
                try:
                    stats["market_news"] = int(parts[2])
                except ValueError:
                    pass
            elif "🔵 参考" in parts[1]:
                try:
                    stats["reference"] = int(parts[2])
                except ValueError:
                    pass
        if "覆盖声明" in line:
            m_cov = re.search(r"账号\s*(\d+/\d+)", line)
            if m_cov:
                stats["coverage"] = m_cov.group(1)
            m_cut = re.search(r"数据截至\s*(\d{2}:\d{2})", line)
            if m_cut:
                stats["data_cutoff"] = m_cut.group(1)
        if "缺片" in line and line.lstrip().startswith(">"):
            stats["has_gap"] = True
            stats["gap_detail"] = re.sub(r"^[>\s⚠️*]+", "", line).strip()
        if not stats["data_cutoff"]:
            m_gen = re.search(
                r"报告生成时间[:：]\s*\d{4}-\d{2}-\d{2}\s+(\d{2}:\d{2})", line
            )
            if m_gen:
                stats["data_cutoff"] = m_gen.group(1)
    return stats


def _extract_card_inputs(
    date: str,
    report_md: str,
    sidecar: dict[str, Any] | None,
) -> tuple[list[dict[str, str]], dict[str, Any], str]:
    """合并 sidecar（优先）与 md 兜底，得到 `(must_read_items, stats, no_must_read_reason)`。"""
    md_stats = extract_stats(report_md)
    md_items = _extract_must_read_items_from_md(report_md)

    no_must_read_reason = ""
    m_reason = re.search(r"今日无必读[：:（(]([^）)\n]+)", report_md)
    if m_reason:
        no_must_read_reason = m_reason.group(1).strip()

    if not sidecar:
        return md_items, md_stats, no_must_read_reason

    counts = sidecar.get("counts") or {}
    cov = sidecar.get("coverage") or {}
    stats = dict(md_stats)
    for key in ("must_read", "worth_reading", "market_news", "reference"):
        if key in counts:
            stats[key] = int(counts[key])

    total_acc = cov.get("enabled_accounts") or cov.get("total_users")
    ok_acc = cov.get("successful")
    if total_acc is not None and ok_acc is not None:
        stats["coverage"] = f"{ok_acc}/{total_acc}"
    if cov.get("data_cutoff"):
        stats["data_cutoff"] = str(cov["data_cutoff"])
    failed = int(cov.get("failed") or 0)
    blocked = int(cov.get("blocked_articles") or 0)
    if failed > 0 or blocked > 0:
        stats["has_gap"] = True
        if cov.get("gap_detail"):
            stats["gap_detail"] = str(cov["gap_detail"])
        elif not stats["gap_detail"]:
            stats["gap_detail"] = f"失败 {failed} / 被拦 {blocked}"

    selected = sidecar.get("selected") or sidecar.get("articles") or []
    sidecar_must: list[dict[str, str]] = []
    if isinstance(selected, list):
        for art in selected:
            if not isinstance(art, dict):
                continue
            prio = str(art.get("priority", "")).lower()
            if prio in ("must_read", "必读", "🔴 必读"):
                sidecar_must.append(
                    {
                        "title": str(art.get("title") or ""),
                        "author": str(art.get("author") or ""),
                        "summary": str(art.get("summary") or ""),
                    }
                )
    must_items = sidecar_must if sidecar_must else md_items

    if sidecar.get("no_must_read_reason"):
        no_must_read_reason = str(sidecar["no_must_read_reason"])

    return must_items, stats, no_must_read_reason


def merge_run_meta(meta_path: Path, updates: dict[str, Any]) -> None:
    """原子合并更新 `.last_run_meta.json`，保留已有字段。"""
    existing: dict[str, Any] = {}
    if meta_path.exists():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                existing = loaded
        except (OSError, json.JSONDecodeError) as exc:
            _logger.warning(f"读取现有 run_meta 失败，将新建: {exc}")
    existing.update(updates)
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = meta_path.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, meta_path)


def _is_card_v2_enabled() -> bool:
    val = os.environ.get("CARD_V2_ENABLED", "0").strip().lower()
    return val in ("1", "true", "on", "yes")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="生成价值投资日报飞书摘要与 Card V2 JSON")
    ap.add_argument("--date", default=None, help="YYYY-MM-DD，默认今天")
    ap.add_argument(
        "--report-dir",
        default=None,
        help="日报目录（默认 data/daily_reports；影子目录不会触碰生产 .last_run_meta.json）",
    )
    ap.add_argument(
        "--card-json",
        default=None,
        help="写出 Card V2 JSON 路径（传入时自动启用写出；否则仅在 CARD_V2_ENABLED=1 时写出）",
    )
    ap.add_argument(
        "--run-meta",
        default=None,
        help="显式指定 .last_run_meta.json 合并写入路径",
    )
    ap.add_argument(
        "--no-run-meta",
        action="store_true",
        help="禁止写入 .last_run_meta.json",
    )
    ap.add_argument(
        "--debug-log",
        default=None,
        help="热点 LLM 诊断日志路径（默认 logs/push_feishu_debug.log）",
    )
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    date = args.date or datetime.now().strftime("%Y-%m-%d")
    report_dir = Path(args.report_dir) if args.report_dir else REPORT_DIR
    is_default_report_dir = report_dir.resolve() == REPORT_DIR.resolve()
    debug_log = Path(args.debug_log) if args.debug_log else None

    _logger.info(f"生成日报推送摘要 - {date}")

    # 1. 读取日报 md（必选）与 sidecar json（可选优先）
    try:
        report_md = read_today_report(date, report_dir=report_dir)
        _logger.info(f"日报读取成功: {len(report_md)} 字符")
    except FileNotFoundError as e:
        _logger.error(str(e))
        print("⚠️ 今日日报文件不存在")
        return 1

    sidecar = load_report_sidecar(date, report_dir=report_dir)

    # 2. 提取数据
    must_read_items, stats, no_must_read_reason = _extract_card_inputs(
        date, report_md, sidecar
    )
    must_read_titles = [item["title"] for item in must_read_items if item.get("title")]

    # 3. 生成热点摘要（含 hot_mode 与诊断日志）
    _logger.info("生成今日热点摘要...")
    hot_topics, hot_mode = generate_hot_topics_summary_with_meta(
        report_md, debug_log=debug_log
    )

    # 4. IMA 链接与本机 HTML 路径
    note_url = os.environ.get("IMA_NOTE_URL", "")
    html_candidate = (report_dir / f"{date}.html").resolve()
    local_html_path = str(html_candidate) if html_candidate.exists() else ""

    # 5. 按需生成双载荷 card.json
    card_json_path: Path | None = None
    if args.card_json:
        card_json_path = Path(args.card_json)
    elif _is_card_v2_enabled():
        card_json_path = report_dir / f"{date}.card.json"

    if card_json_path is not None:
        card_doc = build_card_document(
            date=date,
            hot_topics=hot_topics,
            hot_mode=hot_mode,
            must_read_items=must_read_items,
            stats=stats,
            ima_note_url=note_url,
            local_html_path=local_html_path,
            no_must_read_reason=no_must_read_reason,
            color="orange" if stats.get("has_gap") else "blue",
        )
        errs = validate_card_document(card_doc)
        if errs:
            _logger.error(f"card.json 校验失败，放弃写出: {errs}")
        else:
            card_json_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_card = card_json_path.with_suffix(".json.tmp")
            tmp_card.write_text(
                json.dumps(card_doc, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp_card, card_json_path)
            _logger.info(f"已写出飞书卡 V2 JSON: {card_json_path}")

    # 6. 原子合并 hot_mode 到 run_meta（影子/非默认目录未显式指定时不碰生产 meta）
    target_meta: Path | None = None
    if not args.no_run_meta:
        if args.run_meta:
            target_meta = Path(args.run_meta)
        elif is_default_report_dir and os.environ.get("REPORT_V2_SHADOW", "0") != "1":
            target_meta = RUN_META_PATH

    if target_meta is not None:
        meta_updates: dict[str, Any] = {"hot_mode": hot_mode}
        if card_json_path is not None and card_json_path.exists():
            meta_updates["card_json_path"] = str(card_json_path)
        merge_run_meta(target_meta, meta_updates)

    # 7. 保持 stdout 摘要段输出（兼容旧 wrapper 与日志审计）
    output = [
        f"📊 **价值投资日报 - {date}**",
        "",
        "📰 **今日热点**",
        hot_topics,
        "",
        f"🔴 **必读文章（{stats['must_read']}篇）**",
    ]
    if must_read_titles:
        for i, title in enumerate(must_read_titles[:5], 1):
            output.append(f"{i}. {title[:80]}")
    elif no_must_read_reason:
        output.append(f"今日无必读文章（{no_must_read_reason}）")
    else:
        output.append("今日无必读文章")
    output.append("")
    output.append(
        f"📊 统计：🔴 必读 {stats['must_read']} | "
        f"🟡 值得关注 {stats['worth_reading']} | "
        f"📰 市场资讯 {stats['market_news']}"
    )
    if note_url:
        output.append("")
        output.append(f"📄 查看完整日报：{note_url}")

    print("\n".join(output))
    _logger.info(f"摘要生成完成 (hot_mode={hot_mode})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
