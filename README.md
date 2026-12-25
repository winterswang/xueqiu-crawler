# 雪球价值投资日报爬虫与分析系统（V2.0）

自动爬取指定雪球大 V 专栏文章，执行 AI 价值投资分析、去重选文、生成 Markdown + 单文件 HTML 加强版日报，并推送至 IMA 笔记、IMA 知识库、飞书交互卡片（V2）与本地工作台镜像。

## 核心特性

- **统一采集层（Crawl Gateway）**：`CRAWL_ENGINE=gateway`（OpenCLI 优先、nodriver 兜底），含频控、熔断、SQLite 审计与 7 天 `skip_cache.json` 丢弃去重。
- **V2.0 日报生成（`generate_report_v2.py`）**：
  - 并发分析（默认并发 4）+ 16K 长文上限 + 截断标注 + 08:20 SLA 时间守卫。
  - 真标题提取（正文 H1 优先 + `$…$` 清洗）与绝对发布时间（`publish_ts`）。
  - 规则硬约束选文（HC-01 转载封顶 / HC-02 同账号必读 ≤1 / HC-04 可核数据门槛 / HC-07 晒收益降级 / HC-08 降级理由枚举）+ 按题材裁剪深度维度。
  - 5 条去重（DD-1…DD-5）+ 3 条去啰嗦（LN-1…LN-3）+ 薄日模式 + 参考有效文章附摘要。
- **四渠道交付**：
  1. **IMA 笔记**（`publish_daily_report.py`）：完整 Markdown 日报，幂等更新。
  2. **IMA 知识库原文**（`sync_raw_articles_to_ima.py`）：仅同步必读/值得关注/市场资讯原文，支持 `XQ_KB_TITLE_PREFIX="[价值日报] "` 前缀区分跨线数据。
  3. **飞书交互卡片 V2**（`push_feishu.py` + `feishu_card_v2.py`）：`{date}.card.json` 双载荷（Card 2.0 优先、Card 1.0 自动回退，≤3500 字符），热点 LLM 修复（`max_tokens=1024` + reasoning 回退 + 结构化兜底 + 诊断日志）。
  4. **单文件 HTML 加强版**（`report_v2/render_html.py`）：离线零外链，含 Sticky TOC、`<details>` 最小折叠、实时搜索与 `<mark>` 高亮、亮/暗色切换、3 档字号与 `@media print` 打印样式；Markdown 同时供本地工作台（`23:30 wb status`）与 08:30 晨研使用。
- **产物哨与质量线**：`check_daily_health.py` 默认 3 判据不变，新增 `--quality` 4 检（SLA / 覆盖 / 可读性 / 必读）与 `data/quality_log.jsonl`。

## 流水线架构

```
config/accounts.yaml (19 账号配置，17 启用 / 2 休眠停用)
        ↓
crawl_gateway (CRAWL_ENGINE=gateway；OpenCLI 优先 + skip_cache.json 去重)
        ↓
data/{user_id}/{article_id}.md + data/index.json + data/.last_crawl_stats.json
        ↓
generate_report_v2.py (REPORT_VERSION=v2；并发分析 → select → dedupe → render_md / render_html)
  (回退：REPORT_VERSION=v1 → generate_report.py)
        ↓
data/daily_reports/{date}.md + {date}.html + {date}.json + data/.last_run_meta.json
        ↓
publish_daily_report.py (IMA 笔记)
  → sync_raw_articles_to_ima.py (IMA 知识库原文，带 [价值日报] 前缀)
  → push_feishu.py (热点摘要 + {date}.card.json → wrapper 发飞书卡 V2)
```

## 目录结构

```
xueqiu-crawler/
├── config/
│   ├── accounts.yaml          # 雪球账号列表（含 enabled 开关）
│   ├── config.yaml            # 爬虫、模型（唯一来源）、16K 截断与重试配置
│   ├── report_v2.yaml         # V2 选文/去重/薄日阈值配置
│   └── sites.yaml             # crawl_gateway 站点与频控配置
├── crawl_gateway/             # 统一爬取网关（SQLite 审计、频控、熔断、雪球 adapter）
├── scripts/
│   ├── report_v2/             # V2 纯逻辑包（schema/select/dedupe/render_md/render_html）
│   ├── generate_report_v2.py  # V2 日报生成入口（并发 + 影子模式 + run_meta）
│   ├── generate_report.py     # V1 日报生成入口（保留用于 1 行回退）
│   ├── analyzer.py            # AI 质量分析、评分与 Prompt
│   ├── publish_daily_report.py # IMA 笔记发布
│   ├── sync_raw_articles_to_ima.py # 入选原文同步 IMA 知识库
│   ├── push_feishu.py         # 热点摘要 + Card V2 JSON 生成
│   ├── feishu_card_v2.py      # 飞书 Card 2.0 / 1.0 双载荷构造与校验
│   ├── check_daily_health.py  # 产物哨（3 判据）+ V2 质量线（--quality 4 检）
│   ├── parse_daily_report.py  # 日报入选文章解析器
│   ├── run_daily.sh           # 每日完整流水线（支持 --crawl-only / --skip-crawl）
│   └── llm_config.py          # LLM 模型唯一解析入口
├── data/
│   ├── {user_id}/             # 按用户分目录存储文章
│   ├── daily_reports/         # 生产日报（.md / .html / .json / .card.json）
│   ├── daily_reports_v2/      # 影子模式输出目录（REPORT_V2_SHADOW=1）
│   ├── index.json             # 文章索引（原子写入）
│   ├── skip_cache.json        # 采集丢弃去重缓存（TTL 7 天）
│   └── quality_log.jsonl      # 每日质量线记录
├── docs/                      # 设计与运维文档（V2 手册见 docs/report_v2.md）
├── tests/                     # 自动化测试套件
└── logs/
```

## 安装与配置

```bash
pip install -r requirements.txt
cp .env.example .env   # 填入 ARK_API_KEY / IMA 凭证等
```

主要环境变量开关（详见 `docs/report_v2.md`）：
- `CRAWL_ENGINE=gateway`（可选 `legacy` 回退）
- `REPORT_VERSION=v2`（改 `v1` 一键回退旧版）
- `REPORT_V2_SHADOW=0`（设为 `1` 时仅写 `data/daily_reports_v2/`，跳过 IMA/KB/飞书发布）
- `REPORT_V2_HTML=1`（设为 `0` 不生成 `.html`）
- `CARD_V2_ENABLED=1`（设为 `0` 卡片回退旧正则摘要模式）
- `XQ_KB_TITLE_PREFIX="[价值日报] "`（置空恢复无前缀）

## 常用命令

```bash
# 1. 完整每日流水线（生产由每日 08:00 调度触发）
bash scripts/run_daily.sh

# 仅重跑分析与发布（跳过爬取）
bash scripts/run_daily.sh --skip-crawl

# 2. V2 独立运行 / 影子回放（不发布、不覆盖生产日报）
venv/bin/python scripts/generate_report_v2.py --date 2026-12-25 --shadow-dir data/daily_reports_v2

# 3. 产物哨与 V2 质量线检查
venv/bin/python scripts/check_daily_health.py --json --date 2026-12-25
venv/bin/python scripts/check_daily_health.py --quality --date 2026-12-25
venv/bin/python scripts/check_daily_health.py --quality --date 2026-12-25 --report-dir data/daily_reports_v2 --no-log

# 4. 单独生成飞书卡 V2 JSON（不发真实消息）
venv/bin/python scripts/push_feishu.py --date 2026-12-25 --card-json data/daily_reports_v2/2026-12-25.card.json --no-run-meta

# 5. Crawl Gateway 运维检查
venv/bin/python -m crawl_gateway --config config/sites.yaml --db data/gateway.sqlite3 verify --site xueqiu
venv/bin/python -m crawl_gateway --config config/sites.yaml --db data/gateway.sqlite3 stats --site xueqiu

# 6. 测试与代码检查
venv/bin/python -m pytest tests/ -q
ruff check . && ruff format --check .
```

## 定时调度

- 每日 **08:00** 由 Cindy 调度（`xueqiu-crawler-daily-report`，`0 8 * * *`）调用 `~/.hermes/scripts/xueqiu_crawler_daily_cron.sh` → `scripts/run_daily.sh`，SLA 目标 **08:20 前落盘**（08:30 晨研可读）。

## 文档导航

- [docs/report_v2.md](docs/report_v2.md)：V2.0 运行手册、开关回退表与晨研通知说明
- [docs/report_design.md](docs/report_design.md)：V2.0 日报格式契约（C-1…C-10）与 Prompt 规格
- [docs/crawl_gateway_design.md](docs/crawl_gateway_design.md) / [docs/crawl_gateway_migration_plan.md](docs/crawl_gateway_migration_plan.md)：Crawl Gateway 架构与生产迁移记录
- [PROJECT_LOG.md](PROJECT_LOG.md)：版本发布与技术债务跟踪
