# 价值投资日报 V2.0 运行手册与切换指南

> 版本：V2.1 | 更新日期：2026-12-26 | 基线回滚点：`v1.0-baseline-20261225`（V2.0 基线 `ee80931`）
>
> V2.1 = V2.0 + ① D 跨日主线轻量版 + ② C 指标口径修正（meta_line_ratio 排除必需行），**首个生效轮 2026-12-27 08:00**。

## 1. 产物清单（每日 08:00 调度，目标 ≤08:20 落盘）

| 产物 | 路径 | 说明 |
|---|---|---|
| 日报主文（Markdown） | `data/daily_reports/{date}.md` | 遵守契约 C-1…C-10，供 IMA 笔记、KB 选文、工作台镜像、08:30 晨研共用 |
| 单文件 HTML 加强版 | `data/daily_reports/{date}.html` | 离线自包含（0 外链）：Sticky TOC、`<details>` 最小折叠、搜索+高亮、亮/暗色、3 档字号、`@media print` |
| 结构化 Sidecar | `data/daily_reports/{date}.json` | 覆盖、计数、入选文章、去重/可读性 metrics |
| 飞书卡 V2 JSON | `data/daily_reports/{date}.card.json` | 双载荷（Card 2.0 `card_payload` + Card 1.0 `card_payload_v1` + `summary_text`），≤3500 字符，无反馈按钮 |
| 运行元信息 | `data/.last_run_meta.json` | 耗时分解、token 统计、`sla_ok`、`html_ok`、`hot_mode`、`skip_reasons` |
| 每日质量记录 | `data/quality_log.jsonl` | `check_daily_health.py --quality` 每日追加一行 |

> 影子模式（`REPORT_V2_SHADOW=1`）写入 `data/daily_reports_v2/`，不发布 IMA、不同步 KB、不发飞书卡、不触碰生产 `.last_run_meta.json`。
> 热修口径（2026-12-25）：`title_quality` 对有效真标题保底 5 分（含深度关键词 10 分，仅占位符或 `<4` 字给 0 分）；`## 一、今日要点` / `top_points` 在必读 `<3` 篇时按排序从「值得关注」补足至最多 3 条（必读 ≥3 篇直接取必读、上限 5 条，不从「参考」硬凑）。

## 2. 开关与一键回退（`.env` / `config/config.yaml`）

| 开关 | V2 正式值 | 回退值 | 生效时机 |
|---|---|---|---|
| `REPORT_VERSION` | `v2` | `v1` | 下次 08:00（或 `--skip-crawl` 重跑） |
| `REPORT_V2_SHADOW` | `0` | `1` | 同上（退回仅影子落盘不发布） |
| `CARD_V2_ENABLED` | `1` | `0` | wrapper 回退旧正则抓日志 + `simple_card` |
| `REPORT_V2_HTML` | `1` | `0` | 不生成 `.html`（不报错） |
| `CARD_HTML_FILE_BUTTON` | `0`（保守默认） | `0` | `0` 时仅放 IMA 按钮并在底部附本机 HTML 路径；待 T-03 实测确认后可切 `1` |
| `XQ_KB_TITLE_PREFIX` | `"[价值日报] "` | `""` | 恢复无前缀上传 IMA 知识库 |
| `analysis.max_content_chars` | `16000` | `8000` | `config/config.yaml` 1 行回退 |

- 紧急补发 V1：将 `.env` 改回 `REPORT_VERSION=v1`，执行 `bash scripts/run_daily.sh --skip-crawl`。
- 备份文件：`.env.bak-20261225`、`~/.hermes/scripts/xueqiu_crawler_daily_cron.sh.bak-20261225`、git tag `v1.0-baseline-20261225`。

## 3. 质量线与周抽检

```bash
# 原产物哨（3 判据，cron-watch 继续使用）
venv/bin/python scripts/check_daily_health.py --json --date YYYY-MM-DD

# V2 质量线（4 检：Q1 SLA / Q2 覆盖 / Q3 可读性 / Q4 必读，默认追加 quality_log.jsonl）
venv/bin/python scripts/check_daily_health.py --quality --date YYYY-MM-DD

# 影子目录验收（不污染 quality_log.jsonl）
venv/bin/python scripts/check_daily_health.py --quality --date YYYY-MM-DD --report-dir data/daily_reports_v2 --no-log
```

- **PM 周抽检（人工）**：每周随机抽取 5 条核心观点或可核数据，点击原帖链接核对数字/主体/方向/时间（目标一致率 ≥95%），记录在 `docs/quality_audits/{date}.md`。

## 4. 给 08:30 晨研（研究助理）的变更通知草稿（仅起草，待 PM/主控确认后转发）

> **主题**：【变更通知】雪球价值投资日报 V2.0 将于 2026-12-26 08:00 生效（文件路径与引用口径不变）
>
> 你好，价值投资日报已完成 V2.0 重构，预计于 **2026-12-26 08:00** 自然轮正式生效（目标 ≤08:20 落盘，确保 08:30 晨研可读）。请知悉以下结构变化（无需修改代码，引用仍按 `[B]` 线索口径）：
>
> 1. **文件路径与核心锚点不变**：主产物仍为 `data/daily_reports/{YYYY-MM-DD}.md`（23:30 工作台镜像照旧），`### 🔴 必读` / `### 🟡 值得关注` / `### 📰 市场资讯` / `### 🔵 参考` 与每篇原帖链接保持兼容。
> 2. **新增首屏声明与溯源信息**：
>    - 顶部新增 `> **覆盖声明**：启用账号 17/17… · 数据截至 HH:MM`；若存在采集失败/被拦或分析超时，首屏将紧跟 `> ⚠️ **缺片声明**：…`，便于晨研第一时间识别数据完整性。
>    - 新增「一、今日要点」与速览每条自带原帖 `[原文](url)` 链接；每篇详情增加「发布时刻」与「可核数据（含原文短引）」；有效参考文章附一行 ≤40 字摘要。
> 3. **删除低密度冗余段落**：
>    - 移除旧版「大V今日动态」「关注方向」「今日总结」三个统计段；移除每篇末尾重复的 `**总结**：` 行及每篇头部重复的模型名。
>    - 头部 `### ⚠️ 风险与机会` 改为指向各篇「关键风险」的一行指针，不再复制截断单篇风险文本。
>    - 深度评价按文章题材（公司/行业/宏观/投资理念）裁剪维度，不再出现「本文未涉及管理层」等空转段；低产日（有效 ≤3 篇）启用薄日精简版式。
> 4. **IMA 知识库标题前缀**：本线同步至「雪球内容数据」知识库的入选原文标题将统一加前缀 `[价值日报] `，便于与舆情线 CSV 区分检索。
>
> 如有任何解析或阅读适配问题，请随时反馈，我们支持 `.env` 一行快速回退 V1。

## 5. V2.1 增量（生效日 2026-12-27 08:00）

### 5.1 范围

| 编号 | 改动 | 说明 |
|---|---|---|
| **D** | 跨日主线轻量版 | 读近 7 日 `data/daily_reports/{date}.json`（影子期 `data/daily_reports_v2/`），索引 `must_read`/`worth_reading` 入选文章的 `event_key` 与主标的 `stocks[0]`（归一化：去空白+小写+剥离括号内市场代码）；`event_key` 优先 → 主标的回退；**零 LLM**（`llm_calls` / `tokens_total` 不增）。匹配到前日记录时，在**详写文章（非薄日）**的「相关股票」行后渲染 `- **续**：上次 YYYY-MM-DD（近 7 日第 N 次）· 上次结论：≤40 字 · [上次原文](url)`（仅必读/值得关注详写文章、仅 `prev_count_7d≥1`；参考/薄日不渲染）。 |
| **C** | 指标口径修正 | `meta_line_ratio` 改口径：只统计**冗余元信息行**（`- **字数**`、`- **评分**`、`**… 分析：**`、`**总结**：`、重复模型名）÷ 非空行，**排除必需行**（作者/链接/相关股票/可核数据/长文截断/降级/文末时间·模型·爬取状态·新增文章）；新增只读信息项 `meta_required_ratio`（必需行占比，不设目标）。新口径目标 ≤5%（旧口径 8.2–9.5% 留档）。 |

新增观察指标：`continuation_marked_count`（写进 `{date}.json["metrics"]`，当日被打「续」标记的详写篇数）。

### 5.2 开关与回退

| 开关 | 位置 | 默认 | 回退 |
|---|---|---|---|
| `crossday.enabled` | `config/report_v2.yaml` | `true` | `false`（1 行，次日生效 → 不加载历史、不渲染「续」行，退回 V2.0 行为，无需 revert commit） |
| `crossday.history_days` | `config/report_v2.yaml` | `7` | 任意正整数（回溯窗口天数） |

- C 口径是只读指标，不改报告正文；回退 = `git revert` 两个 V2.1 commit（`feat(v2.1/crossday)` / `fix(v2.1/metrics)`）。
- 若 12-27 自然轮异常：`git revert` 两个 V2.1 commit + 置 `crossday.enabled: false`，V2.0 行为不受影响（V2.0 基线 `ee80931`）；`v1.0-baseline-20261225` 与 `REPORT_VERSION=v1` 为最终兜底。

### 5.3 复算记录（2026-12-26 只读）

| 日期 | 旧口径 meta_line_ratio | 新口径 meta_line_ratio | meta_required_ratio（仅信息） |
|---|---|---|---|
| 2026-12-25（影子） | 8.4% | **0.0%** ✓ | 13.1% |
| 2026-12-26（首轮） | 9.54% | **0.0%** ✓ | 12.1% |

- 12-25 无历史、12-26 与 12-25 无同 `event_key`/主标的 → 两日 `continuation_marked_count` 均为 0（符合预期；12-27 起带 12-26 历史自然轮生效）。
