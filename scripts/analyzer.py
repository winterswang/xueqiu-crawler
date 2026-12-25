#!/usr/bin/env python3
"""
AI 分析总结模块 - 重构版

使用智谱 GLM-5 模型对投资文章进行深度分析
- 质量检测：内容 > 200 字符才走 GLM-5
- 优先级分类：必读/值得关注/参考
- 详细分析：核心观点、价值投资评估、相关股票
"""

import os
import sys
import json
import re
import threading
import time
import difflib
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).parent.parent))

from logging_utils import get_logger, log_parse_failure, log_api_call
from llm_config import load_config, resolve_model, resolve_provider

try:
    from title_guard import is_usable_title, normalize_title
except ImportError:
    from scripts.title_guard import is_usable_title, normalize_title

# 自加载 .env（不依赖 shell 环境变量传递，兼容 cron/手动调用等场景）
try:
    from dotenv import load_dotenv

    _env_path = Path(__file__).resolve().parent.parent / '.env'
    if _env_path.exists():
        load_dotenv(_env_path)
except ImportError:
    pass

try:
    from anthropic import Anthropic
except ImportError:
    print("请安装 anthropic: pip install anthropic")
    Anthropic = None

try:
    from openai import OpenAI as OpenAIClient
except ImportError:
    print("请安装 openai: pip install openai")
    OpenAIClient = None


# ============ 市场分类与热门股票口径（T1-2 共享函数） ============

_MARKET_ORDER = ('A股', '港股', '美股', '日股')

_US_STOCK_WHITELIST = frozenset(
    {
        'AAPL',
        'MSFT',
        'GOOGL',
        'GOOG',
        'AMZN',
        'META',
        'TSLA',
        'NVDA',
        'AMD',
        'INTC',
        'NFLX',
        'DIS',
        'BA',
        'CAT',
        'JPM',
        'GS',
        'MS',
        'V',
        'MA',
        'JNJ',
        'PFE',
        'UNH',
        'HD',
        'MCD',
        'KO',
        'PEP',
        'WMT',
        'COST',
        'TGT',
        'SBUX',
        'NKE',
        'UPS',
        'FDX',
        'CSCO',
        'ORCL',
        'IBM',
        'CRM',
        'ADBE',
        'ACN',
        'QCOM',
        'TXN',
        'AVGO',
        'BMBM',
        'MTCH',
        'HOOD',
        'COIN',
        'MSTR',
        'SQ',
        'SHOP',
        'DDOG',
        'SNOW',
        'CRWD',
        'ZM',
        'ROKU',
        'PYPL',
        'SNAP',
        'UBER',
        'LYFT',
        'ABNB',
        'RIVN',
        'LCID',
        'PLTR',
        'SOFI',
        'UPST',
        'AFRM',
        'SPCX',
        'ASML',
        'IONQ',
        'TSM',
        'PDD',
        'BABA',
        'JD',
        'BIDU',
        'NIO',
        'XPEV',
        'LI',
        'FUTU',
        'TCOM',
        'MELI',
        'SE',
        'ARM',
        'MU',
        'LRCX',
        'KLAC',
        'AMAT',
        'MRVL',
        'SMCI',
        'APP',
        'RDDT',
        'BRK.B',
        'BRK-B',
        'BRK.A',
        'BRK-A',
        'F',
        'C',
        'T',
    }
)

_PAREN_CODE_RE = re.compile(r'[（(]\s*([^（）()]+?)\s*[)）]')


def extract_stock_code(stock: str) -> str:
    """从 `股票名(CODE)` / `$股票名(CODE)$` / 裸代码中提取规范代码。"""
    if not stock:
        return ''
    cleaned = stock.strip().strip('$').strip()
    if not cleaned:
        return ''
    matches = _PAREN_CODE_RE.findall(cleaned)
    if matches:
        return matches[-1].strip()
    return cleaned


def classify_stock_market(stock: str) -> str:
    """判断股票所属市场（支持 `名称(CODE)`、全角括号、`$...$` 与裸代码）。"""
    stock_clean = (stock or '').strip().strip('$').strip()
    if not stock_clean:
        return '其他'

    has_parens = bool(_PAREN_CODE_RE.search(stock_clean))
    code = extract_stock_code(stock_clean)
    code_up = code.upper()
    full_up = stock_clean.upper()

    # 1. 港股: 00883.HK, 09988.HK, 3690.HK, HK00700, 港股...
    if (
        '.HK' in code_up
        or '.HK' in full_up
        or '港股' in stock_clean
        or re.match(r'^HK\d{4,5}$', code_up)
    ):
        return '港股'

    # 2. A股显式后缀/前缀: 601567.SH, 002379.SZ, 830799.BJ, SH000688, SZ300750
    if (
        code_up.endswith(('.SH', '.SZ', '.BJ'))
        or re.search(r'\.(SH|SZ|BJ)\b', full_up)
        or 'A股' in stock_clean
        or re.match(r'^(SH|SZ|BJ)\d{6}$', code_up)
    ):
        return 'A股'

    # 3. 日股: 9984.T, 7974.TYO, 日股...
    if (
        code_up.endswith(('.T', '.TYO'))
        or re.search(r'\d+\.T\b', full_up)
        or '日股' in stock_clean
    ):
        return '日股'

    # 4. 纯 6 位数字 → A股 (600519, 000858, 300750, 688981)
    if re.match(r'^\d{6}$', code_up) or re.match(r'^\d{6}$', stock_clean):
        return 'A股'
    if not has_parens and re.match(r'^[0-9]{6}', stock_clean):
        return 'A股'

    # 5. 括号内 5 位 0 开头数字（港股常见省去 .HK，如 首钢朗泽(02553)）
    if re.match(r'^0\d{4}$', code_up):
        return '港股'

    # 6. 美股: 白名单 / 显式标记 / 规范英文代码
    if '美股' in stock_clean:
        return '美股'
    if code_up in _US_STOCK_WHITELIST:
        return '美股'
    # 括号内提取的纯大写美股代码（含 BRK.B / BRK-B，1-5 字母）
    if has_parens and re.match(r'^[A-Z]{1,5}([.-][A-Z])?$', code):
        return '美股'
    # 裸美股代码：纯大写字母（2-5 字符，允许 . 或 - 股份类别）
    if re.match(r'^[A-Z][A-Z.]{1,4}$', code.replace('-', '')) and not re.match(
        r'^[0-9]', code
    ):
        return '美股'

    return '其他'


def group_stocks_by_market(stocks: List[str]) -> dict:
    """将股票列表按市场分组"""
    groups = {'A股': [], '港股': [], '美股': [], '日股': [], '其他': []}
    for stock in stocks:
        market = classify_stock_market(stock)
        groups[market].append(stock)
    return {k: v for k, v in groups.items() if v}


def summarize_markets(stocks: List[str]) -> dict:
    """统一市场覆盖口径：仅有效市场进入 markets_covered，'其他' 单独计账避免口径矛盾。"""
    groups = group_stocks_by_market(stocks)
    markets_covered = [m for m in _MARKET_ORDER if groups.get(m)]
    other_stocks = list(groups.get('其他', []))
    return {
        'markets_covered': markets_covered,
        'other_stocks': other_stocks,
        'has_other': bool(other_stocks),
        'groups': groups,
    }


def _canonical_stock_key(stock: str) -> str:
    """将同只股票的不同写法（如 `英伟达(NVDA)` 与 `NVDA`）归并到同一 key。"""
    code = extract_stock_code(stock).upper()
    return code or stock.strip().upper()


def rank_hot_stocks(
    items_or_articles: List,
    results: Optional[List[dict]] = None,
    top_n: int = 5,
) -> List[dict]:
    """按出现频次统计热门股票（同篇去重，按频次降序、必读提及数降序、首次出现顺序）。

    支持两种调用方式：
    - `rank_hot_stocks(v2_items, top_n=5)`（元素为 ArticleResultV2 或 dict）
    - `rank_hot_stocks(articles, results, top_n=5)`（兼容 V1 成对入参）
    """
    counts: dict[str, dict] = {}
    seq = 0

    def _record(stocks_list, priority: str, valid: bool):
        nonlocal seq
        if not valid or not stocks_list:
            return
        seen_in_article: set[str] = set()
        for raw in stocks_list:
            stock = (raw or '').strip()
            if not stock:
                continue
            key = _canonical_stock_key(stock)
            if not key or key in seen_in_article:
                continue
            seen_in_article.add(key)
            entry = counts.get(key)
            if entry is None:
                counts[key] = {
                    'stock': stock,
                    'code': extract_stock_code(stock),
                    'count': 1,
                    'must_read_count': 1 if priority == 'must_read' else 0,
                    'market': classify_stock_market(stock),
                    '_seq': seq,
                }
                seq += 1
            else:
                entry['count'] += 1
                if priority == 'must_read':
                    entry['must_read_count'] += 1
                # 优先保留带中文名+括号代码的完整展示形式（如 英伟达(NVDA) > NVDA）
                if '(' in stock and '(' not in entry['stock']:
                    entry['stock'] = stock
                elif len(stock) > len(entry['stock']) and '（' in stock:
                    entry['stock'] = stock

    if results is not None:
        for _article, result in zip(items_or_articles, results):
            analysis = (result or {}).get('analysis') or {}
            _record(
                analysis.get('related_stocks', []),
                (result or {}).get('priority', 'reference'),
                bool((result or {}).get('quality_passed', True) and analysis),
            )
    else:
        for item in items_or_articles:
            if isinstance(item, dict):
                stocks_list = item.get('stocks') or item.get('related_stocks') or []
                priority = item.get('priority', 'reference')
                valid = bool(item.get('quality_passed', True))
            else:
                stocks_list = getattr(item, 'stocks', None) or []
                priority = getattr(item, 'priority', 'reference')
                valid = bool(getattr(item, 'quality_passed', True))
            _record(stocks_list, priority, valid)

    ranked = sorted(
        counts.values(),
        key=lambda x: (-x['count'], -x['must_read_count'], x['_seq']),
    )
    return [
        {
            'stock': x['stock'],
            'code': x['code'],
            'count': x['count'],
            'market': x['market'],
        }
        for x in ranked[:top_n]
    ]


# ============ 质量检测 ============


def check_article_quality(article: dict) -> Tuple[bool, List[str]]:
    """
    质量检测（综合版，合并 quality_check.py 的 4 项检测）

    Returns:
        (passed, issues): 是否通过，问题列表
    """
    issues = []

    title = article.get('title', '')
    content = article.get('content', '')

    # 标题检测
    if not title or len(title.strip()) < 3:
        issues.append("标题为空或过短")

    # 内容检测。「抓不到全文、只剩首页摘要」的条目用 80 字门槛（摘要实测
    # 143-199 字，用 200 会把整批摘要挡在 LLM 分析之外）；自有账号的短帖仍走 200。
    # 标题/作者/发布时间等检测不变。
    min_content = 80 if article.get('content_source') == 'excerpt' else 200
    if not content or len(content.strip()) < min_content:
        issues.append(f"正文为空或过短({len(content)}字符)")

    # 作者检测
    if not article.get('author'):
        issues.append("作者为空")

    # 发布时间检测
    if not article.get('publish_time'):
        issues.append("发布时间为空")

    # 关键检测：标题和正文必须合格
    critical_issues = ['标题为空或过短', '正文为空或过短']
    has_critical = any(any(ci in i for ci in critical_issues) for i in issues)

    return (not has_critical, issues)


# 无实质内容的占位/敷衍标题（不计标题质量分）
_TITLE_QUALITY_KEYWORDS = ('深度', '分析', '研究', '估值', '财报', '年报', '护城河')
_TITLE_QUALITY_PLACEHOLDERS = frozenset(
    {
        '无标题',
        '未命名',
        'untitled',
        'mark',
        'repost',
        '转发',
        '收藏',
        '转发学习',
        '查看图片',
        '展开',
        '全文',
        '阅读全文',
        '雪球',
        '雪球-聪明的投资者都在这里',
    }
)


def score_title_quality(title: str) -> int:
    """计算标题质量分（最高 10 分，V2.0 N-1 热修口径）.

    - 空标题 / 站点或列表占位符 / 纯数字 / 去首尾标点后 < 4 字 → 0 分
    - 有效正常标题含深度分析关键词 → 10 分
    - 有效正常标题（不再以 len(title) > 20 惩罚精炼真标题）→ 5 分
    """
    cleaned = normalize_title(title or '')
    if not cleaned or not is_usable_title(cleaned):
        return 0
    core = cleaned.strip(' \t\r\n。！？!?.…·—–-_~')
    if len(core) < 4 or core.isdigit():
        return 0
    if (
        cleaned.lower() in _TITLE_QUALITY_PLACEHOLDERS
        or core.lower() in _TITLE_QUALITY_PLACEHOLDERS
    ):
        return 0
    if any(kw in cleaned for kw in _TITLE_QUALITY_KEYWORDS):
        return 10
    return 5


def calculate_priority_score(article: dict, analysis: dict = None) -> dict:
    """
    计算优先级评分详情

    Returns:
        {
            'total': 总分,
            'content_depth': 内容深度分,
            'keywords': 关键词分,
            'category': 主题归类分,
            'core_points': 核心观点分,
            'title_quality': 标题质量分
        }
    """
    content = article.get('content', '')
    title = article.get('title', '')

    scores = {
        'content_depth': 0,
        'keywords': 0,
        'category': 0,
        'core_points': 0,
        'title_quality': 0,
        'total': 0,
    }

    # 1. 内容深度评分（最高 30 分）
    content_len = len(content)
    if content_len > 5000:
        scores['content_depth'] = 30
    elif content_len > 3000:
        scores['content_depth'] = 25
    elif content_len > 1500:
        scores['content_depth'] = 15
    elif content_len > 500:
        scores['content_depth'] = 5

    # 2. 价值投资关键词评分（最高 25 分）
    deep_keywords = [
        # A股/港股传统价值投资术语
        '估值',
        'PE',
        'PB',
        'ROE',
        'ROIC',
        'DCF',
        '自由现金流',
        '护城河',
        '安全边际',
        '商业模式',
        '竞争优势',
        '壁垒',
        '财报',
        '年报',
        '季报',
        '业绩',
        '内在价值',
        '价值投资',
        '毛利率',
        '净利率',
        '利润率',
        '周转率',
        '管理层',
        '资本配置',
        '股东回报',
        # 通用深度分析关键词（覆盖海外市场/行业研究）
        '深度',
        '剖析',
        '研究',
        '分析',
        '访谈',
        'CEO',
        '行业',
        '竞争格局',
        '盈利',
        '增长',
        '空间',
        '景气度',
        '供需',
        '产能',
        '份额',
        '渗透率',
        '风险',
        '催化剂',
        '展望',
        '预测',
    ]
    keyword_hits = sum(1 for kw in deep_keywords if kw in title + content)
    scores['keywords'] = min(keyword_hits * 2, 25)

    # 2.1 作者权重分（最高 10 分）- 深度大V加分，媒体号不加分
    author = article.get('author', '')
    premium_authors = [
        'MZInvest',
        '逸修1',
        'Waterzzz',
        '仓又加错-Leo',
        '慧博',
        'Ricky',
        '不明真相的群众',
        '李想',
        '大道无形我有型',
    ]
    if any(pa in author for pa in premium_authors):
        scores['author_bonus'] = 10
    else:
        scores['author_bonus'] = 0

    # 3. GLM-5 分析结果评分
    if analysis:
        # 3.1 主题归类（最高 10 分）
        category = analysis.get('category', '')
        if category == '公司研究':
            scores['category'] = 10
        elif category == '行业分析':
            scores['category'] = 7
        elif category == '投资理念':
            scores['category'] = 5

        # 3.4 核心观点数量（每个 2 分，最高 10 分）
        core_points = analysis.get('core_points', [])
        scores['core_points'] = min(len(core_points) * 2, 10)

    # 4. 标题质量（最高 10 分）
    scores['title_quality'] = score_title_quality(title)

    # 计算总分
    scores['total'] = sum(
        [
            scores['content_depth'],
            scores['keywords'],
            scores.get('author_bonus', 0),
            scores['category'],
            scores['core_points'],
            scores['title_quality'],
        ]
    )

    return scores


def classify_priority(article: dict, analysis: dict = None) -> str:
    """
    优先级分类 V2 - 基于内容质量与价值投资相关性综合评分

    评分维度：
    1. 内容深度（字数）- 最高 30 分
    2. 价值投资关键词 - 最高 25 分
    3. 主题归类 - 最高 10 分
    4. 核心观点数量 - 最高 10 分
    5. 标题质量 - 最高 10 分
    总分：最高 85 分

    Returns:
        'must_read' | 'worth_reading' | 'reference'
    """
    scores = calculate_priority_score(article, analysis)
    total = scores['total']

    # 根据总分确定优先级
    # 必读：60+ 分（高质量价值投资分析）
    # 值得关注：40-59 分（有价值的分析）
    # 市场资讯：<40分 或 标题带收评/IPO追踪/IPO前哨/年中/盘点（流水线媒体内容）
    # 参考：短状态/预告
    title = article.get('title', '')
    is_news = any(
        kw in title for kw in ['收评', 'IPO追踪', 'IPO前哨', '年中盘点', 'IPO', '新股']
    )
    if is_news and total < 60:
        return 'market_news'
    if total >= 60:
        return 'must_read'
    elif total >= 30:
        return 'worth_reading'
    else:
        return 'reference'


# ============ 文章分析器 ============


class ArticleAnalyzer:
    """文章分析器 - GLM-5 深度分析"""

    def __init__(self, api_key: str = None, provider: str = None, config: dict = None):
        """
        Args:
            config: 从 config.yaml 读取的配置 dict（含 analysis.models）
        """
        self.logger = get_logger()
        self.client = None
        self._call_local = threading.local()
        self.stats = {
            "total_calls": 0,
            "parse_success": 0,
            "parse_failed": 0,
            "api_errors": 0,
            "retry_count": 0,
            "total_latency_ms": 0,
            "success_calls": 0,
            "input_tokens": 0,
            "output_tokens": 0,
        }

        # 模型 id 走唯一解析入口（scripts/llm_config.py）。没传 config 时自己读
        # config.yaml——不再用兜底模型名，那是隐藏的第二来源（见 PROJECT_LOG D-009）
        active_config = config if config is not None else load_config()
        analysis_cfg = active_config.get('analysis', {})
        self.provider = resolve_provider(provider, config=active_config)
        self.model_name = resolve_model(self.provider, config=active_config)
        self.max_content_chars = analysis_cfg.get('max_content_chars', 8000)

        # 重试配置
        retry_cfg = analysis_cfg.get('retry', {})
        self.retry_max = retry_cfg.get('max_retries', 3)
        self.retry_base_delay = retry_cfg.get('base_delay_ms', 2000) / 1000.0
        self.retry_max_delay = retry_cfg.get('max_delay_ms', 30000) / 1000.0
        self.retry_backoff = retry_cfg.get('backoff_multiplier', 2.0)
        self.retry_http_codes = retry_cfg.get(
            'retry_on_http_codes', [429, 529, 502, 503, 504]
        )
        self.request_timeout = retry_cfg.get('request_timeout_ms', 120000) / 1000.0

        # API Key 解析：优先传入的 api_key > 环境变量
        # minimax provider 已迁到字节 coding plan，优先 ARK_API_KEY，兼容旧 MINIMAX_API_KEY
        if api_key:
            self.api_key = api_key
        elif self.provider == 'minimax':
            self.api_key = os.environ.get('ARK_API_KEY', '') or os.environ.get(
                'MINIMAX_API_KEY', ''
            )
        else:
            self.api_key = os.environ.get('BAILIAN_API_KEY', '')

        # 兜底：provider=minimax 时也尝试 BAILIAN_API_KEY，反之亦然
        if not self.api_key and self.provider == 'minimax':
            self.api_key = os.environ.get('BAILIAN_API_KEY', '')
            if self.api_key:
                self.logger.warning("MINIMAX_API_KEY 未设置，回退使用 BAILIAN_API_KEY")
        if not self.api_key and self.provider != 'minimax':
            self.api_key = os.environ.get('MINIMAX_API_KEY', '')
            if self.api_key:
                self.logger.warning("BAILIAN_API_KEY 未设置，回退使用 MINIMAX_API_KEY")

        if self.provider == 'minimax':
            # 字节 coding plan（OpenAI 兼容接口），取代即将废弃的 MiniMax 官方 anthropic baseURL。
            # 默认 minimax-m3；api_key 优先 ARK_API_KEY。
            # 注：不再读旧的 MINIMAX_BASE_URL（.env 中可能残留官方地址会污染），改用 ARK 专属变量。
            minimax_base = os.environ.get(
                'ARK_CODING_BASE_URL',
                'https://ark.cn-beijing.volces.com/api/coding/v3',
            )
            # coding plan 用 ARK_API_KEY，未显式传入时优先取环境变量
            if not api_key:
                self.api_key = os.environ.get('ARK_API_KEY', '') or self.api_key
            if self.api_key and OpenAIClient:
                try:
                    self.client = OpenAIClient(
                        api_key=self.api_key,
                        base_url=minimax_base,
                        max_retries=0,
                        timeout=self.request_timeout,
                    )
                    self.logger.info(
                        f"MiniMax(coding plan) 客户端初始化成功: model={self.model_name}, "
                        f"timeout={self.request_timeout}s, retry_max={self.retry_max}, "
                        f"base_url={minimax_base}"
                    )
                except Exception as e:
                    self.logger.error(f"MiniMax(coding plan) 客户端初始化失败: {e}")
                    self.client = None
            else:
                self.logger.warning(
                    f"MiniMax(coding plan) 客户端未初始化: api_key={'有' if self.api_key else '无'}, "
                    f"OpenAIClient={'可用' if OpenAIClient else '不可用'}"
                )
        elif self.provider == 'aliyun' and self.api_key:
            self.client = OpenAIClient(
                api_key=self.api_key,
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            )
        elif self.api_key and OpenAIClient:
            self.client = OpenAIClient(
                api_key=self.api_key,
                base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            )

    def _call_minimax_with_retry(self, prompt: str, title: str) -> Optional[str]:
        """
        调用 MiniMax API，带指数退避重试和详细日志

        重试策略:
        - 529 (overloaded): 指数退避 2s → 4s → 8s → ... → max 30s
        - 429/502/503/504: 同上
        - NetworkError / Timeout: 同上
        - 其他错误 (4xx): 不重试

        Returns:
            成功返回 response text，失败返回 None
        """
        last_error = None

        for attempt in range(self.retry_max + 1):  # 首次 + 重试
            t0 = time.time()

            log_api_call(
                "start",
                title=title[:60],
                model=self.model_name,
                attempt=attempt,
                max_attempts=self.retry_max + 1,
                prompt_chars=len(prompt),
            )

            try:
                resp = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=8192,
                )
                latency_ms = int((time.time() - t0) * 1000)

                # 提取文本（OpenAI 兼容格式）
                usage = getattr(resp, 'usage', None)
                input_tokens = getattr(usage, 'prompt_tokens', 0) if usage else 0
                output_tokens = getattr(usage, 'completion_tokens', 0) if usage else 0
                choice = resp.choices[0] if getattr(resp, 'choices', None) else None
                stop_reason = (
                    getattr(choice, 'finish_reason', 'unknown') if choice else 'unknown'
                )
                response = (
                    choice.message.content if choice and choice.message else ""
                ) or ""

                # 部分模型会将推理放在 reasoning_content，正文为空时尝试回退提取
                if not response and choice and choice.message:
                    reasoning = getattr(choice.message, 'reasoning_content', None)
                    if reasoning:
                        self.logger.warning(
                            f"MiniMax 正文为空，从 reasoning_content 提取 (长度={len(reasoning)})"
                        )
                        json_start = reasoning.rfind('{')
                        response = (
                            reasoning[json_start:] if json_start != -1 else reasoning
                        )

                log_api_call(
                    "success",
                    title=title[:60],
                    model=self.model_name,
                    attempt=attempt,
                    latency_ms=latency_ms,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    response_chars=len(response),
                    stop_reason=str(stop_reason),
                )

                self.stats["total_latency_ms"] += latency_ms
                self.stats["success_calls"] += 1
                self.stats["input_tokens"] += int(input_tokens or 0)
                self.stats["output_tokens"] += int(output_tokens or 0)
                self._call_local.last_meta = {
                    "tokens_in": int(input_tokens or 0),
                    "tokens_out": int(output_tokens or 0),
                    "latency_ms": latency_ms,
                }
                return response

            except Exception as e:
                latency_ms = int((time.time() - t0) * 1000)
                error_type = type(e).__name__
                error_str = str(e)[:200]

                # 判断是否可重试
                retryable = False
                error_code = None

                # Anthropic SDK 异常分类
                if hasattr(e, 'status_code'):
                    error_code = e.status_code
                    retryable = error_code in self.retry_http_codes
                elif hasattr(e, 'response') and hasattr(e.response, 'status_code'):
                    error_code = e.response.status_code
                    retryable = error_code in self.retry_http_codes
                elif isinstance(error_str, str):
                    # 从错误消息中提取 HTTP 状态码
                    for code in self.retry_http_codes:
                        if str(code) in error_str:
                            error_code = code
                            retryable = True
                            break
                    # Network/timeout 错误也可重试
                    if any(
                        kw in error_type.lower()
                        for kw in ('timeout', 'connection', 'network', 'apierror')
                    ):
                        retryable = True
                    if any(
                        kw in error_str.lower()
                        for kw in ('timeout', 'connection refused', 'reset by peer')
                    ):
                        retryable = True

                log_api_call(
                    "failure",
                    title=title[:60],
                    model=self.model_name,
                    attempt=attempt,
                    latency_ms=latency_ms,
                    error_type=error_type,
                    error_code=error_code,
                    error_message=error_str,
                    retryable=retryable,
                    is_last_attempt=(attempt >= self.retry_max),
                )

                last_error = e

                if not retryable or attempt >= self.retry_max:
                    break

                # 计算退避延迟
                delay = min(
                    self.retry_base_delay * (self.retry_backoff**attempt),
                    self.retry_max_delay,
                )
                self.stats["retry_count"] += 1

                log_api_call(
                    "retry",
                    title=title[:60],
                    attempt=attempt,
                    next_attempt=attempt + 1,
                    delay_ms=int(delay * 1000),
                    reason=error_type,
                    error_code=error_code,
                )

                self.logger.warning(
                    f"MiniMax 调用失败 (attempt={attempt}, retryable={retryable}): "
                    f"{title[:40]}, {error_type}"
                    + (f"(HTTP {error_code})" if error_code else "")
                    + f", {delay:.1f}s 后重试"
                )
                time.sleep(delay)

        # 所有重试耗尽
        self.logger.error(
            f"MiniMax 调用最终失败 (共 {self.retry_max + 1} 次尝试): "
            f"{title[:40]}, last_error={type(last_error).__name__}: {str(last_error)[:100]}"
        )
        raise last_error

    def analyze_article(self, article: dict) -> dict:
        """分析单篇文章"""
        # 质量检测
        passed, issues = check_article_quality(article)

        if not passed:
            return {
                'quality_passed': False,
                'issues': issues,
                'priority': 'reference',
                'analysis': None,
            }

        # GLM-5 分析
        if not self.client:
            return self._mock_analysis(article)

        prompt = self._build_prompt(article)
        title = article.get('title', 'N/A')
        content_len = len(article.get('content', '') or '')
        truncated = content_len > self.max_content_chars
        truncated_at = self.max_content_chars if truncated else None
        analyzed_content_chars = (
            min(content_len, self.max_content_chars) if truncated else content_len
        )
        self._call_local.last_meta = {
            "tokens_in": 0,
            "tokens_out": 0,
            "latency_ms": 0,
        }

        try:
            t_call = time.time()
            if self.provider == 'minimax':
                response = self._call_minimax_with_retry(prompt, title)
            else:
                completion = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": prompt}],
                )
                latency_ms = int((time.time() - t_call) * 1000)
                usage = getattr(completion, 'usage', None)
                t_in = int(getattr(usage, 'prompt_tokens', 0) or 0) if usage else 0
                t_out = int(getattr(usage, 'completion_tokens', 0) or 0) if usage else 0
                self.stats["input_tokens"] += t_in
                self.stats["output_tokens"] += t_out
                self._call_local.last_meta = {
                    "tokens_in": t_in,
                    "tokens_out": t_out,
                    "latency_ms": latency_ms,
                }
                response = completion.choices[0].message.content
            call_meta = getattr(self._call_local, "last_meta", {})
            self.stats["total_calls"] += 1
            self.logger.debug(
                f"LLM 调用成功: {article.get('title', 'N/A')[:40]}, provider={self.provider}, model={self.model_name}"
            )
            analysis = self._parse_response(response, article)

            # 校验 LLM 响应完整性
            if not self._validate_analysis(analysis):
                missing = self._missing_fields(analysis)
                self.logger.warning(
                    f"LLM 响应字段不完整, 缺失={missing}, title={article.get('title', 'N/A')[:40]}"
                )
                analysis = self._repair_analysis(analysis, article)
            else:
                # 补齐 V2 选文字段保守默认值（缺字段保守降级，不阻塞）
                analysis = self._normalize_v2_fields(analysis)

            # 计算优先级和评分详情
            scores = calculate_priority_score(article, analysis)
            priority = classify_priority(article, analysis)
            priority, demoted = _demote_if_pnl_showoff(priority, analysis)
            # 转载封顶在晒收益降级之后叠加：两者互不覆盖，先记先得的降级原因
            _p2, _d2 = _demote_if_reprint(priority, article)
            if _d2:
                priority, demoted = _p2, _d2

            return {
                'quality_passed': True,
                'issues': [],
                'priority': priority,
                'scores': scores,
                'demoted': demoted,
                'truncated': truncated,
                'truncated_at': truncated_at,
                'analyzed_content_chars': analyzed_content_chars,
                'tokens_in': call_meta.get('tokens_in', 0),
                'tokens_out': call_meta.get('tokens_out', 0),
                'latency_ms': call_meta.get('latency_ms', 0),
                'analysis': analysis,
            }
        except Exception as e:
            self.stats["api_errors"] += 1
            error_type = type(e).__name__
            error_str = str(e)[:200]
            self.logger.error(
                f"LLM 调用最终失败: {article.get('title', 'N/A')[:40]}, "
                f"type={error_type}, message={error_str}, "
                f"总重试={self.stats['retry_count']}次",
                exc_info=False,
            )
            # 仅对未知异常输出完整 traceback
            if (
                'Overloaded' not in error_type
                and 'RateLimit' not in error_type
                and 'Timeout' not in error_type
            ):
                self.logger.debug(f"异常详情: {e}", exc_info=True)
            return {
                'quality_passed': True,
                'issues': [f"分析失败: {e}"],
                'priority': 'reference',
                'scores': calculate_priority_score(article),
                'analysis': None,
            }

    def _build_prompt(self, article: dict) -> str:
        """构建深度分析 Prompt"""
        title = article.get('title', '无标题')
        author = article.get('author', '未知')
        content = article.get('content', '')
        word_count = len(content)

        # 截取内容（从 config 读取最大字符数）
        truncated = len(content) > self.max_content_chars
        content_text = content[: self.max_content_chars]
        if truncated:
            content_text += "\n\n[注：原文较长，已截断至前 {} 字符]".format(
                self.max_content_chars
            )

        # 抓不到全文时只有首页摘要 —— 必须告诉模型「这不是全文」，
        # 否则它会照着 deep_analysis 的字段要求把缺失信息编出来。
        excerpt_note = ''
        if article.get('content_source') == 'excerpt':
            excerpt_note = """
## 重要说明（务必遵守）
本文是雪球首页热门榜的**页面摘要**（约 100-300 字），不是完整正文，可能被站点折叠截断。
请只依据给定文字提炼观点：
- 不要臆造摘要中没有的数据、事件或结论；
- deep_analysis 中无法从摘要判断的维度，明确写「摘要未提供，需查看原文」；
- summary / core_points 只覆盖摘要里确实出现的内容。
"""

        return f"""你是一位专业的价值投资研究专家，专注于从年报、季报、行业分析中挖掘被低估的信息。

## 分析任务

对以下文章进行深度分析，结构分为两部分：【信息提炼】和【深度评价】。

## 文章信息
- **标题**：{title}
- **作者**：{author}
- **字数**：{word_count} 字

## 正文内容
{content_text}
{excerpt_note}
---

## 输出格式（严格 JSON）

```json
{{
    "summary": "一句话总结这篇文章的核心结论（30字以内）",
    "category": "行业分析 | 公司研究 | 投资理念 | 宏观经济 | 其他",
    "topic_category": "科技/AI/互联网 | 新能源/制造业 | 医药/医疗 | 消费/零售 | 金融/地产/宏观 | 海外市场 | IPO/新股 | 市场策略/投资理念 | 商业航天 | 其他",
    "importance": 3,
    "event_key": "主标的代码/事件类型（如 NVDA/export_control、01378.HK/dividend；无明确事件则留空字符串）",
    "verifiable_facts": [
        {{
            "fact": "可核查的具体财务/经营/行业事实（无可核数字则返回空数组 []，严禁编造）",
            "value": "数值（如 2500）",
            "unit": "单位（如 亿美元 / % / 万吨）",
            "quote": "直接摘自原文的短引（≤40字）"
        }}
    ],
    "is_pnl_showoff": false,
    "related_stocks": ["股票名称(code)", "..."],
    "core_points": [
        "核心观点1：内容饱满，不少于50字，完整呈现论点与依据",
        "核心观点2：内容饱满，不少于50字，完整呈现论点与依据",
        "核心观点3：内容饱满，不少于50字，完整呈现论点与依据"
    ],
    "deep_analysis": {{
        "（仅按下方 category 对应维度输出，不相关的维度不要输出）": "每维不超过120字，直击判断与依据"
    }}
}}
```

## deep_analysis 按题材裁剪规则（必须严格遵守，消除模板空转）
- 当 `category == "公司研究"`：输出 5 个键：`business_quality`（商业模式）、`management`（管理层）、`key_risks`（关键风险）、`competitive_position`（竞争格局）、`outlook`（后续关注）。
- 当 `category == "行业分析"`：只输出 4 个键：`industry_logic`（行业逻辑）、`competitive_position`（竞争格局）、`key_risks`（关键风险）、`outlook`（后续关注）。**禁止输出 `management` 键**。
- 当 `category == "宏观经济"`：只输出 3 个键：`macro_logic`（核心逻辑）、`key_risks`（关键风险）、`outlook`（后续关注）。**禁止输出 `business_quality` / `management` / `competitive_position`**。
- 当 `category == "投资理念"`：只输出 3 个键：`core_method`（核心方法）、`investor_takeaway`（对投资者的启示）、`key_risks`（关键风险）。**禁止输出 `business_quality` / `management` / `competitive_position` / `outlook`**。
- 当 `category == "其他"`：只输出 3 个键：`core_logic`（核心逻辑）、`key_risks`（关键风险）、`outlook`（后续关注）。

## 写作要求
- verifiable_facts：提炼 0-5 条原文中可核验的数字/财务/行业事实，每条必须附带 ≤40 字原文短引 `quote`；若文章无硬数据（如纯理念/感悟贴），必须返回空数组 `[]`，严禁臆造数字
- importance：1-5 整数（5=重大基本面/行业拐点且证据扎实，4=重要深度分析，3=一般有价值参考，2=常规跟踪/浅层观点，1=低信息量）
- event_key：用「主标的代码/英文短事件名」格式标识核心事件（如 `NVDA/export_control`、`00883.HK/capex`），便于同事件跨作者归并；非事件类文章置 `""`
- is_pnl_showoff：文章主体若是「晒自己账户赚了多少 / 亏了多少」（累计收益、回撤金额、
  几年赚了几十万几百万、账户翻几倍），置 true；只是记录持仓变化、或分析公司财报业绩的，
  一律 false
- core_points 要有观点、有数据支撑，不是复述原文
- deep_analysis 每维 ≤120 字；`key_risks` 用短句要点（分号或短句列出），**禁止使用「第一是/第二是」序号式罗列**
- 只写本文实际提供的判断与依据，**禁止写「本文并非公司研究」「本文未涉及/未评价管理层」「综上所述」「需要注意的是」等空转套话**
- 语言简洁专业，直接切入要点
- JSON 字符串内部如需使用英文双引号，必须转义为 \"
- 禁止在字段值中直接出现未转义的英文双引号
- 输出必须能被 Python json.loads 直接解析
- 不要输出 JSON 以外的任何解释文本
- 请确保输出是有效的 JSON"""

    def _extract_json_candidate(self, response: str) -> str:
        """Extract the most likely JSON object text from an LLM response."""
        if not response:
            return ''
        json_match = re.search(
            r'```json\s*(\{.*?\})\s*```', response, re.DOTALL | re.IGNORECASE
        )
        if json_match:
            return json_match.group(1).strip()
        fenced_match = re.search(r'```\s*(\{.*?\})\s*```', response, re.DOTALL)
        if fenced_match:
            return fenced_match.group(1).strip()
        start = response.find('{')
        end = response.rfind('}')
        if start != -1 and end != -1 and end > start:
            return response[start : end + 1].strip()
        return response.strip()

    def _repair_unescaped_quotes_in_json_strings(self, text: str) -> str:
        """Repair common MiniMax JSON issue: bare quotes inside string values.

        Conservative state-machine repair:
        - Quotes followed by JSON structural delimiters (: , } ]) close strings.
        - Other unescaped quotes encountered while inside a string are treated as
          literal content and escaped as \".
        """
        if not text:
            return text

        out = []
        in_string = False
        escape = False
        n = len(text)

        for i, ch in enumerate(text):
            if not in_string:
                out.append(ch)
                if ch == '"':
                    in_string = True
                continue

            if escape:
                out.append(ch)
                escape = False
                continue

            if ch == '\\':
                out.append(ch)
                escape = True
                continue

            if ch == '"':
                j = i + 1
                while j < n and text[j].isspace():
                    j += 1
                next_ch = text[j] if j < n else ''
                if next_ch in {':', ',', '}', ']'} or next_ch == '':
                    out.append(ch)
                    in_string = False
                else:
                    out.append('\\"')
                continue

            out.append(ch)

        return ''.join(out)

    def _parse_json_with_local_repair(
        self, response: str, title: str, strategy_name: str
    ) -> Optional[dict]:
        """Parse JSON after deterministic local repair for unescaped quotes."""
        candidate = self._extract_json_candidate(response)
        if not candidate:
            return None
        repaired = self._repair_unescaped_quotes_in_json_strings(candidate)
        result = json.loads(repaired)
        self.stats["parse_success"] += 1
        self.logger.debug(f"JSON解析成功(strategy={strategy_name}): {title[:40]}")
        return result

    def _extract_string_field_from_raw(
        self, response: str, field: str, limit: int = None
    ) -> str:
        """Best-effort extraction of a JSON string field from malformed raw text."""
        m = re.search(rf'"{re.escape(field)}"\s*:\s*"', response)
        if not m:
            return ''
        start = m.end()
        chars = []
        escape = False
        for i in range(start, len(response)):
            ch = response[i]
            if escape:
                chars.append(ch)
                escape = False
                continue
            if ch == '\\':
                chars.append(ch)
                escape = True
                continue
            if ch == '"':
                j = i + 1
                while j < len(response) and response[j].isspace():
                    j += 1
                if j >= len(response) or response[j] in {',', '}', ']'}:
                    break
                chars.append(ch)
                continue
            chars.append(ch)
        value = ''.join(chars).strip()
        return value[:limit] if limit else value

    def _extract_string_array_from_raw(
        self, response: str, field: str, max_items: int = None
    ) -> list:
        """Best-effort extraction of a JSON string array from malformed raw text."""
        m = re.search(rf'"{re.escape(field)}"\s*:\s*\[', response)
        if not m:
            return []
        i = m.end()
        items = []
        n = len(response)
        while i < n:
            while i < n and (response[i].isspace() or response[i] == ','):
                i += 1
            if i >= n or response[i] == ']':
                break
            if response[i] != '"':
                i += 1
                continue
            i += 1
            chars = []
            escape = False
            while i < n:
                ch = response[i]
                if escape:
                    chars.append(ch)
                    escape = False
                    i += 1
                    continue
                if ch == '\\':
                    chars.append(ch)
                    escape = True
                    i += 1
                    continue
                if ch == '"':
                    j = i + 1
                    while j < n and response[j].isspace():
                        j += 1
                    if j >= n or response[j] in {',', ']'}:
                        i = j
                        break
                    chars.append(ch)
                    i += 1
                    continue
                chars.append(ch)
                i += 1
            item = ''.join(chars).strip()
            if item:
                items.append(item)
                if max_items and len(items) >= max_items:
                    break
            if i < n and response[i] == ']':
                break
            if i < n and response[i] == ',':
                i += 1
        return items

    def _partial_analysis_from_raw(self, response: str) -> dict:
        """Build a useful partial analysis from malformed JSON instead of empty [解析异常]."""
        summary = self._extract_string_field_from_raw(
            response, 'summary', 100
        ) or self._extract_summary_from_raw(response)
        category = (
            self._extract_string_field_from_raw(response, 'category', 30) or '其他'
        )
        topic_category = (
            self._extract_string_field_from_raw(response, 'topic_category', 30)
            or '其他'
        )
        # 标准化主题分类
        valid_topics = {
            '科技/AI/互联网',
            '新能源/制造业',
            '医药/医疗',
            '消费/零售',
            '金融/地产/宏观',
            '海外市场',
            'IPO/新股',
            '市场策略/投资理念',
            '商业航天',
            '其他',
        }
        if topic_category not in valid_topics:
            topic_category = '其他'
        core_points = self._extract_string_array_from_raw(
            response, 'core_points', max_items=3
        )
        if not core_points:
            core_points = [
                '[部分解析] JSON 结构异常，已保留可提取摘要；请查看原文获取完整分析'
            ]

        deep = {
            'business_quality': self._extract_string_field_from_raw(
                response, 'business_quality'
            )
            or '[部分解析] 未能提取商业模式字段',
            'management': self._extract_string_field_from_raw(response, 'management')
            or '[部分解析] 未能提取管理层字段',
            'key_risks': self._extract_string_field_from_raw(response, 'key_risks')
            or '[部分解析] 未能提取关键风险字段',
            'competitive_position': self._extract_string_field_from_raw(
                response, 'competitive_position'
            )
            or '[部分解析] 未能提取竞争格局字段',
            'outlook': self._extract_string_field_from_raw(response, 'outlook')
            or '[部分解析] 未能提取后续关注字段',
        }
        return {
            'category': category,
            'topic_category': topic_category,
            'related_stocks': self._extract_stocks_from_raw(response),
            'core_points': core_points,
            'summary': summary,
            'deep_analysis': deep,
        }

    def _parse_response(self, response: str, article: dict = None) -> dict:
        """解析 LLM 响应 - 精确提取 JSON 对象（5 层 fallback）"""
        title = (article or {}).get('title', '未知文章')
        strategies_failed = []

        try:
            # Strategy 1: fenced code block with json
            json_match = re.search(r'```json\s*(\{.*?\})\s*```', response, re.DOTALL)
            if json_match:
                result = json.loads(json_match.group(1))
                self.stats["parse_success"] += 1
                self.logger.debug(f"JSON解析成功(strategy=code_block): {title[:40]}")
                return result
        except Exception as e:
            strategies_failed.append(f"code_block: {e}")

        try:
            # Strategy 2: raw_decode — first complete JSON object
            # Handles truncated/malformed JSON gracefully
            decoder = json.JSONDecoder()
            start = response.find('{')
            if start != -1:
                obj, end = decoder.raw_decode(response[start:])
                self.stats["parse_success"] += 1
                self.logger.debug(f"JSON解析成功(strategy=raw_decode): {title[:40]}")
                return obj
        except Exception as e:
            strategies_failed.append(f"raw_decode: {e}")

        try:
            # Strategy 3: strip markdown artifacts and retry
            cleaned = re.sub(r'^[\s\S]*?```json\s*', '', response)
            cleaned = re.sub(r'\s*```[\s\S]*$', '', cleaned)
            result = json.loads(cleaned)
            self.stats["parse_success"] += 1
            self.logger.debug(f"JSON解析成功(strategy=cleaned): {title[:40]}")
            return result
        except Exception as e:
            strategies_failed.append(f"cleaned: {e}")

        try:
            # Strategy 4: deterministic local repair for common MiniMax malformed JSON
            result = self._parse_json_with_local_repair(response, title, "local_repair")
            if result is not None:
                return result
            strategies_failed.append("local_repair: no JSON candidate found")
        except Exception as e:
            strategies_failed.append(f"local_repair: {e}")

        # Strategy 5: retry — ask LLM to fix its own broken JSON
        if strategies_failed:
            try:
                fixed_response = self._retry_json_fix(response, article)
                if fixed_response:
                    # Re-run strategies 1-3 on corrected response
                    try:
                        json_match = re.search(
                            r'```json\s*(\{.*?\})\s*```', fixed_response, re.DOTALL
                        )
                        if json_match:
                            result = json.loads(json_match.group(1))
                            self.stats["parse_success"] += 1
                            self.logger.debug(
                                f"JSON解析成功(strategy=retry+code_block): {title[:40]}"
                            )
                            return result
                    except Exception:
                        pass
                    try:
                        decoder = json.JSONDecoder()
                        start = fixed_response.find('{')
                        if start != -1:
                            obj, _ = decoder.raw_decode(fixed_response[start:])
                            self.stats["parse_success"] += 1
                            self.logger.debug(
                                f"JSON解析成功(strategy=retry+raw_decode): {title[:40]}"
                            )
                            return obj
                    except Exception:
                        pass
                    try:
                        cleaned = re.sub(r'^[\s\S]*?```json\s*', '', fixed_response)
                        cleaned = re.sub(r'\s*```[\s\S]*$', '', cleaned)
                        result = json.loads(cleaned)
                        self.stats["parse_success"] += 1
                        self.logger.debug(
                            f"JSON解析成功(strategy=retry+cleaned): {title[:40]}"
                        )
                        return result
                    except Exception:
                        pass
                    try:
                        return self._parse_json_with_local_repair(
                            fixed_response, title, "retry+local_repair"
                        )
                    except Exception as e:
                        strategies_failed.append(f"retry: {e}")
            except Exception as e:
                strategies_failed.append(f"retry: {e}")

        # All strategies failed — log full diagnostics and return graceful fallback
        self.stats["parse_failed"] += 1
        strategy_detail = "; ".join(strategies_failed)
        log_parse_failure(title, response, strategy_detail)

        # Final fallback: preserve useful fields when full JSON parsing is impossible.
        return self._partial_analysis_from_raw(response)

    def _extract_summary_from_raw(self, response: str) -> str:
        """从原始响应中尝试提取 summary 字段"""
        m = re.search(r'"summary"\s*:\s*"([^"]+)"', response)
        if m:
            return m.group(1)[:100]
        lines = [
            ln.strip()
            for ln in response.split('\n')
            if ln.strip() and not ln.strip().startswith('```')
        ]
        for line in lines[:5]:
            if len(line) > 10 and ('{' not in line or '}' not in line):
                return line[:80]
        return response[:80].replace('\n', ' ') if response else '响应为空'

    def _extract_stocks_from_raw(self, response: str) -> list:
        """从原始响应中尝试提取 related_stocks"""
        stocks = []
        m = re.search(r'"related_stocks"\s*:\s*\[([^\]]+)\]', response)
        if m:
            items = re.findall(r'"([^"]+)"', m.group(1))
            stocks.extend(items[:5])
        return stocks

    def _retry_json_fix(self, broken_response: str, article: dict) -> Optional[str]:
        """Strategy 4: ask LLM to fix its own broken JSON.

        Sends a short correction prompt with the original malformed response,
        then returns the corrected text. Returns None if retry fails or times out.
        """
        title = (article or {}).get('title', '未知文章')
        retry_prompt = (
            "The following JSON has formatting errors that prevent parsing. "
            "Fix the JSON and return ONLY the corrected JSON object, "
            "no markdown fences or other text:\n\n" + broken_response
        )
        try:
            if self.provider == 'minimax':
                fixed = self._call_minimax_with_retry(retry_prompt, f"fix:{title[:30]}")
            elif self.client:
                completion = self.client.chat.completions.create(
                    model=self.model_name,
                    messages=[{"role": "user", "content": retry_prompt}],
                    max_tokens=8192,
                )
                fixed = completion.choices[0].message.content
            else:
                return None
            self.stats["retry_count"] += 1
            self.logger.info(f"JSON解析retry: {title[:40]}")
            return fixed
        except Exception as e:
            self.logger.warning(f"JSON retry 失败: {title[:40]}: {e}")
            return None

    def get_stats(self) -> dict:
        """获取分析统计"""
        return dict(self.stats)

    REQUIRED_ANALYSIS_FIELDS = [
        'summary',
        'category',
        'topic_category',
        'core_points',
        'deep_analysis',
    ]

    def _validate_analysis(self, analysis: dict) -> bool:
        """校验 LLM 分析响应是否包含所有必需字段"""
        if not analysis:
            return False
        for field in self.REQUIRED_ANALYSIS_FIELDS:
            if field not in analysis or analysis[field] is None:
                return False
        # core_points 必须是非空列表
        if (
            not isinstance(analysis.get('core_points'), list)
            or len(analysis['core_points']) == 0
        ):
            return False
        # deep_analysis 必须是非空 dict
        if (
            not isinstance(analysis.get('deep_analysis'), dict)
            or len(analysis['deep_analysis']) == 0
        ):
            return False
        return True

    def _missing_fields(self, analysis: dict) -> list:
        """返回缺失的字段列表"""
        missing = []
        if not analysis:
            return self.REQUIRED_ANALYSIS_FIELDS
        for field in self.REQUIRED_ANALYSIS_FIELDS:
            if field not in analysis or analysis[field] is None:
                missing.append(field)
        if (
            not isinstance(analysis.get('core_points'), list)
            or len(analysis.get('core_points', [])) == 0
        ):
            missing.append('core_points(非空)')
        if (
            not isinstance(analysis.get('deep_analysis'), dict)
            or len(analysis.get('deep_analysis', {})) == 0
        ):
            missing.append('deep_analysis(非空)')
        return missing

    def _normalize_v2_fields(self, analysis: dict) -> dict:
        """规范化 V2 选文字段（缺字段保守降级，移除废弃 sentiment）。"""
        if not isinstance(analysis, dict):
            return analysis

        # 废弃 sentiment 字段（T1-5）
        analysis.pop('sentiment', None)

        # verifiable_facts: 缺失或异常 → 保守置空 []（触发 HC-04 不进必读）
        raw_facts = analysis.get('verifiable_facts')
        normalized_facts = []
        if isinstance(raw_facts, list):
            for item in raw_facts:
                if not isinstance(item, dict):
                    continue
                fact = str(item.get('fact') or '').strip()
                value = str(item.get('value') or '').strip()
                unit = str(item.get('unit') or '').strip()
                quote = str(item.get('quote') or '').strip()[:40]
                if not fact or (not value and not quote):
                    continue
                normalized_facts.append(
                    {
                        'fact': fact,
                        'value': value,
                        'unit': unit,
                        'quote': quote,
                    }
                )
                if len(normalized_facts) >= 5:
                    break
        analysis['verifiable_facts'] = normalized_facts

        # importance: 1-5 整数，缺失保守默认 3
        raw_imp = analysis.get('importance')
        try:
            imp = int(raw_imp)
            imp = max(1, min(5, imp))
        except (TypeError, ValueError):
            imp = 3
        analysis['importance'] = imp

        # event_key: 规范字符串，缺失置空
        raw_key = analysis.get('event_key')
        if isinstance(raw_key, str):
            event_key = raw_key.strip()
            if event_key.lower() in {'none', 'null', 'n/a', '无'}:
                event_key = ''
        else:
            event_key = ''
        analysis['event_key'] = event_key

        return analysis

    def _repair_analysis(self, analysis: dict, article: dict) -> dict:
        """修复不完整的分析响应，填充缺失字段（按保守降级原则）"""
        if not analysis:
            analysis = {}
        defaults = {
            'summary': article.get('title', '')[:30],
            'category': '其他',
            'topic_category': '其他',
            'related_stocks': [],
            'is_pnl_showoff': False,
            'verifiable_facts': [],
            'importance': 3,
            'event_key': '',
            'core_points': ['[解析异常] LLM 返回不完整，请查看原文'],
            'deep_analysis': {
                'core_logic': 'LLM 返回不完整，无法生成深度分析',
                'key_risks': 'LLM 返回不完整，无法生成深度分析',
                'outlook': 'LLM 返回不完整，无法生成深度分析',
            },
        }
        for key, default in defaults.items():
            if key not in analysis or (
                key not in {'is_pnl_showoff', 'verifiable_facts', 'event_key'}
                and not analysis[key]
            ):
                analysis[key] = default
        return self._normalize_v2_fields(analysis)

    def _mock_analysis(self, article: dict) -> dict:
        """模拟分析（无 API Key 时）"""
        content = article.get('content', '')

        category = '其他'
        if any(kw in content for kw in ['估值', 'PE', 'PB', 'ROE', '净利润', '现金流']):
            category = '公司研究'
        elif any(kw in content for kw in ['行业', '赛道', '竞争', '格局']):
            category = '行业分析'
        elif any(kw in content for kw in ['巴菲特', '价值投资', '安全边际', '护城河']):
            category = '投资理念'

        scores = calculate_priority_score(article)

        return {
            'quality_passed': True,
            'mock': True,  # 标记为非完整分析
            'issues': ['未配置 API Key'],
            'priority': classify_priority(article),
            'scores': scores,
            'analysis': {
                'category': category,
                'topic_category': '其他',
                'related_stocks': [],
                'verifiable_facts': [],
                'importance': 3,
                'event_key': '',
                'core_points': ['需配置 API Key 进行完整分析'],
                'summary': article.get('title', '')[:30],
                'deep_analysis': {
                    'business_quality': '请配置 API Key 后获取完整分析',
                    'management': '请配置 API Key 后获取完整分析',
                    'key_risks': '请配置 API Key 后获取完整分析',
                    'competitive_position': '请配置 API Key 后获取完整分析',
                    'outlook': '请配置 API Key 后获取完整分析',
                },
            },
        }


# ============ 报告生成器 ============


# 转载/汇编识别（2026-11-12 用户 review 后加）
# 起因：11-12 必读 4 篇里 2 篇是转载——「10位世界级投资大佬的100句投资心得
# 文章来源：BWCHINESE中文网」和「光互联行业深度…（慧博出品）」。下钻 9 篇里
# 慧博这个二手汇编号占 3 篇（33%）。问题不在转载本身（卖方研报有信息量），
# 在于转载/汇编与雪球大V原创混在同一套评分里：汇编长文因为「长 + 结构完整」
# 天然拿高分，长期挤占必读位。
# 处置：转载/汇编一律封顶「值得关注」。
# 简化说明：原设想是「命中当日主标的且有增量数据可保留必读」，但「增量数据」
# 无法离线可靠判定，宁可简单可解释。
REPRINT_ACCOUNTS = {'慧博', '慧博智能投研', '慧博投研资讯'}
REPRINT_TITLE_MARKERS = ('文章来源', '慧博出品', '转载', '（转）', '(转)')


def _is_reprint(article: dict) -> bool:
    """作者是二手汇编号，或标题自带转载标记 → 视为转载。"""
    author = (article.get('author') or '').strip()
    if author in REPRINT_ACCOUNTS:
        return True
    title = article.get('title') or ''
    return any(m in title for m in REPRINT_TITLE_MARKERS)


def _demote_if_reprint(priority: str, article: dict) -> tuple[str, str | None]:
    """转载/汇编封顶「值得关注」。返回 `(priority, demoted_reason)`。"""
    if priority == 'must_read' and _is_reprint(article):
        return 'worth_reading', 'reprint'
    return priority, None


def _demote_if_pnl_showoff(
    priority: str, analysis: dict | None
) -> tuple[str, str | None]:
    """晒收益/账户流水 → 直接压到最低优先级（产品口径，2026-10-18 用户要求）。

    不靠分数自然落位：一篇 3500 字的流水贴内容分并不低，会顺着分数进「值得关注」。
    返回 `(priority, demoted_reason)`。
    """
    if _is_truthy((analysis or {}).get('is_pnl_showoff')):
        return 'reference', 'pnl_showoff'
    return priority, None


def _is_truthy(value) -> bool:
    """LLM 偶尔把布尔写成字符串，统一收一下。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {'true', 'yes', '1', '是'}
    return bool(value)


def _article_url(article: dict) -> str:
    """文章链接：条目自带 `url` 时优先用它，其余按 uid/article_id 拼。"""
    return article.get('url') or (
        f"https://xueqiu.com/{article.get('user_id', '')}/{article.get('article_id', '')}"
    )


_SENT_END = '。！？；!?;'
_SENT_SOFT = '，,、：:'


def difflib_ratio(a: str, b: str) -> float:
    """两段文本的相似度（0~1）。用于风险段的近似去重。"""
    return difflib.SequenceMatcher(None, a or '', b or '').ratio()


def clip_sentence(text: str, limit: int = 120) -> str:
    """按句边界截断，不把句子从中间劈开。

    2026-11-12 修：风险段原先是 `key_risk[:120]` 硬切，产出
    「…削弱企业扩产和就业收入创…」这种断在词中间的句子。
    优先收在句末标点；句末标点太靠前（<50%）就退到逗号并加省略号。
    """
    if not text:
        return ''
    t = text.strip()
    if len(t) <= limit:
        return t
    head = t[:limit]
    cut = max(head.rfind(c) for c in _SENT_END)
    if cut >= limit * 0.5:
        return t[: cut + 1]
    cut = max(head.rfind(c) for c in _SENT_SOFT)
    if cut >= limit * 0.5:
        return t[:cut] + '…'
    return head + '…'


def generate_daily_report(
    articles: List[dict],
    results: List[dict],
    output_path: str = None,
    crawl_stats: dict = None,
    model_name: str = None,
) -> str:
    """
    生成每日投研分析报告 v2 - 市场分组 + 操作参考

    Args:
        crawl_stats: 可选，爬取统计（含覆盖率信息）
        model_name: 可选，LLM 模型名（写进报告署名）。不传则走唯一解析入口
    """
    if not model_name:
        model_name = resolve_model()  # 唯一来源见 scripts/llm_config.py
    today = datetime.now().strftime('%Y-%m-%d')

    # 统计
    total = len(articles)
    passed = sum(1 for r in results if r.get('quality_passed'))
    failed = total - passed

    must_read = sum(1 for r in results if r.get('priority') == 'must_read')
    worth_reading = sum(1 for r in results if r.get('priority') == 'worth_reading')
    market_news = sum(1 for r in results if r.get('priority') == 'market_news')
    reference = sum(1 for r in results if r.get('priority') == 'reference')

    # 收集所有股票并按市场分组
    # fix: 同一股票多次提及去重，一只股票只列出一次，多个文章链接合并
    stock_mentions = {}
    for article, result in zip(articles, results):
        if result.get('analysis'):
            for stock in result['analysis'].get('related_stocks', []):
                stock = stock.strip()
                if not stock:
                    continue
                if stock not in stock_mentions:
                    stock_mentions[stock] = []
                stock_mentions[stock].append(
                    {
                        'title': article.get('title', ''),
                        'url': _article_url(article),
                    }
                )

    market_groups = group_stocks_by_market(list(stock_mentions.keys()))

    # 今日覆盖的市场
    markets_covered = [m for m in market_groups.keys() if m != '其他']
    market_desc = '、'.join(markets_covered) if markets_covered else '暂无股票覆盖'

    # 检查是否有 mock 分析
    has_mock = any(r.get('mock') for r in results)

    # 构建报告
    lines = [
        "# 📊 价值投资日报",
        "",
        f"**日期**：{today}",
        "",
    ]

    # Mock 分析警告（仅当检测到时显示）
    if has_mock:
        lines.extend(
            [
                "## ⚠️ 分析警告",
                "",
                "❗ **未配置 API Key**，当前分析为模拟结果，不反映真实文章质量。",
                "   请在 `.env` 中配置 `BAILIAN_API_KEY` 或 `MINIMAX_API_KEY` 后重试。",
                "",
            ]
        )

    overview_lines = [f"- **今日新增**：{total} 篇"]
    lines.extend(
        [
            "---",
            "",
            "## 一、概览",
            "",
            *overview_lines,
            f"- **有效分析**：{passed} 篇（标题与正文通过质量检测）",
            f"- **无效文章**：{failed} 篇（标题或正文过短）",
            "",
            f"- **市场覆盖**：{market_desc}",
            "",
            "---",
            "",
            "## 二、优先级分类",
            "",
            "| 优先级 | 数量 | 说明 |",
            "|--------|------|------|",
            f"| 🔴 必读 | {must_read} | 高质量长文，深度分析 |",
            f"| 🟡 值得关注 | {worth_reading} | 有价值的观点和分析 |",
            f"| 📰 市场资讯 | {market_news} | 收评、IPO新闻、盘面资讯 |",
            f"| 🔵 参考 | {reference} | 短状态/预告类 |",
            "",
            "---",
            "",
            "## 三、📌 今日核心观点速览",
            "",
            "### 🔴 核心观点",
            "",
        ]
    )
    lines.append("")

    has_core = False
    all_risks = []
    # 2026-11-12 修「早报有重复文章」：同一作者就同一事件写两篇长短稿时，
    # 原逻辑一篇一条，产出多条近义要点（如海豚研究君两条 CoreWeave、价值投资新经济
    # 两条阿里 PN15），看起来像重复文章。实测原文相似度只有 6.7% / 18.7%，
    # 不是抓重，是摘要层没聚合。
    # 处置：按 (作者, 主标的) 聚合 —— 留信息量最高的一条做主，其余降为「另：」，
    # 差异点保留但不重复念两遍。
    core_items: dict = {}
    core_order: list = []

    for article, result in zip(articles, results):
        if not result.get('quality_passed') or not result.get('analysis'):
            continue
        priority = result.get('priority', 'reference')
        if priority not in ['must_read', 'worth_reading']:
            continue

        analysis = result['analysis']
        author = article.get('author', '匿名')
        summary = (analysis.get('summary') or '').strip()
        stocks = analysis.get('related_stocks', []) or []
        stock_str = '、'.join(stocks[:2]) if stocks else ''
        try:
            score = int((result.get('scores') or {}).get('total') or 0)
        except (TypeError, ValueError):
            score = 0

        if summary:
            has_core = True
            key = (author, stocks[0] if stocks else '')
            item = core_items.get(key)
            if item is None:
                core_items[key] = {
                    'author': author,
                    'stock_str': stock_str,
                    'summary': summary,
                    'alt': [],
                    'score': score,
                    'n': 1,
                }
                core_order.append(key)
            else:
                item['n'] += 1
                if score > item['score']:
                    # 更完整的那篇当主角，原来那条降级为补充
                    item['alt'].append(item['summary'])
                    item['summary'], item['score'] = summary, score
                    item['stock_str'] = stock_str or item['stock_str']
                else:
                    item['alt'].append(summary)

        # 收集关键风险（存全文，渲染时再按句截断）
        da = analysis.get('deep_analysis', {})
        key_risk = da.get('key_risks', '')
        if key_risk and len(key_risk) > 10:
            all_risks.append(key_risk)

    for key in core_order:
        it = core_items[key]
        head = f"- **{it['author']}**" + (
            f"「{it['stock_str']}」" if it['stock_str'] else ''
        )
        line = f"{head}：{it['summary']}"
        if it['alt']:
            teasers = [clip_sentence(s, 60) for s in it['alt'][:2] if s.strip()]
            line += f"（共 {it['n']} 篇，另：{'；'.join(teasers)}）"
        lines.append(line)

    if not has_core:
        lines.append("暂无核心观点提炼")

    # 风险提示
    lines.append("")
    lines.append("### ⚠️ 风险与机会")
    lines.append("")
    if all_risks:
        # 精确去重 → 近似去重（同一事件的多篇会写出近乎一样的风险段，如今天两条
        # 阿里 PN15）→ 按句截断，不再从词中间劈开
        seen = []
        for risk in sorted(set(all_risks), key=len, reverse=True):
            if any(difflib_ratio(risk, s) > 0.6 for s in seen):
                continue
            seen.append(risk)
            if len(seen) >= 5:
                break
        for risk in seen:
            lines.append(f"- {clip_sentence(risk, 120)}")
    else:
        lines.append("今日无集中风险提示")

    # 新增标的提示（这里暂时简单实现，后续可以比对自选股）
    lines.append("")
    lines.append("### 🆕 关注方向")
    lines.append("")
    hot_topics = {}
    for article, result in zip(articles, results):
        if not result.get('quality_passed') or not result.get('analysis'):
            continue
        analysis = result['analysis']
        category = analysis.get('category', '')
        if category and category not in ['其他', '未分类']:
            hot_topics[category] = hot_topics.get(category, 0) + 1
    if hot_topics:
        top_topics = sorted(hot_topics.items(), key=lambda x: -x[1])[:5]
        for topic, cnt in top_topics:
            lines.append(f"- {topic}（{cnt}篇文章讨论）")
    else:
        lines.append("今日无集中热门话题")

    # 大V今日动态
    lines.append("")
    lines.append("### 👤 大V今日动态")
    lines.append("")
    author_stats = {}
    for article, result in zip(articles, results):
        if not result.get('quality_passed'):
            continue
        author = article.get('author', '匿名')
        if author not in author_stats:
            author_stats[author] = {
                'count': 0,
                'topics': set(),
                'is_media': False,
            }
        author_stats[author]['count'] += 1
        topic = (result.get('analysis') or {}).get('topic_category', '')
        if topic and topic != '其他':
            author_stats[author]['topics'].add(topic)
        # 媒体号识别
        if author in ['海豚研究君', '腾讯新闻', '新浪财经', '格隆汇']:
            author_stats[author]['is_media'] = True

    # 按发文数排序；只列前 15 位（同分保持原顺序）。
    sorted_authors = sorted(author_stats.items(), key=lambda x: -x[1]['count'])[:15]
    for author, stat in sorted_authors:
        media_tag = ' [资讯]' if stat['is_media'] else ''
        topics_str = (
            '、'.join(list(stat['topics'])[:3]) if stat['topics'] else '综合资讯'
        )
        lines.append(f"- **{author}**{media_tag}（{stat['count']}篇）：{topics_str}")

    lines.append("")

    # 文章集合（按优先级排序）
    lines.append("---")
    lines.append("")
    lines.append("## 四、文章详情")
    lines.append("")

    priorities = {
        'must_read': [],
        'worth_reading': [],
        'market_news': [],
        'reference': [],
    }
    for article, result in zip(articles, results):
        priority = result.get('priority', 'reference')
        priorities[priority].append((article, result))

    if priorities['must_read']:
        lines.append("### 🔴 必读")
        lines.append("")
        for i, (article, result) in enumerate(priorities['must_read'], 1):
            lines.extend(_format_article(i, article, result, model_name))

    if priorities['worth_reading']:
        lines.append("### 🟡 值得关注")
        lines.append("")

        # 按主题分组
        TOPIC_EMOJI = {
            '科技/AI/互联网': '🚀',
            '新能源/制造业': '🏭',
            '医药/医疗': '🏥',
            '消费/零售': '🛒',
            '金融/地产/宏观': '🏦',
            '海外市场': '🌏',
            'IPO/新股': '📝',
            '市场策略/投资理念': '📊',
            '商业航天': '🛰️',
            '其他': '📌',
        }

        groups = {}
        for article, result in priorities['worth_reading']:
            topic = result.get('analysis', {}).get('topic_category', '其他')
            if topic not in groups:
                groups[topic] = []
            groups[topic].append((article, result))

        # 按组内文章总分从高到低排序
        def group_score(group_items):
            return sum(r['scores']['total'] for _, r in group_items)

        sorted_topics = sorted(groups.keys(), key=lambda t: -group_score(groups[t]))

        article_idx = 1
        for topic in sorted_topics:
            group_items = groups[topic]
            emoji = TOPIC_EMOJI.get(topic, '📌')
            # 组内文章按单篇分数从高到低
            group_items_sorted = sorted(
                group_items, key=lambda x: -x[1]['scores']['total']
            )
            lines.append(f"#### {emoji} {topic}（{len(group_items_sorted)}篇）")
            lines.append("")
            for article, result in group_items_sorted:
                lines.extend(_format_article(article_idx, article, result, model_name))
                article_idx += 1
            lines.append("")

    if priorities['market_news']:
        lines.append("### 📰 市场资讯")
        lines.append("")
        for i, (article, result) in enumerate(priorities['market_news'], 1):
            lines.extend(_format_article_brief(i, article, result))

    if priorities['reference']:
        lines.append("### 🔵 参考")
        lines.append("")
        for i, (article, result) in enumerate(priorities['reference'], 1):
            lines.extend(_format_article_brief(i, article, result))

    # 总结
    categories = set(r['analysis']['category'] for r in results if r.get('analysis'))
    hot_stocks = [item['stock'] for item in rank_hot_stocks(articles, results, top_n=5)]
    lines.extend(
        [
            "",
            "---",
            "",
            "## 五、今日总结",
            "",
            f"- **主要话题**：{', '.join(categories) if categories else '暂无'}",
            f"- **热门股票**：{', '.join(hot_stocks) if hot_stocks else '无'}",
            "",
            "---",
            "",
            f"*报告生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*",
            f"*分析模型：{model_name}*",
            "",
        ]
    )

    # 爬取覆盖率（当 crawl_stats 可用时）
    if crawl_stats:
        total = crawl_stats.get('total_users', 0)
        ok = crawl_stats.get('successful', 0)
        fail = crawl_stats.get('failed', 0)
        if fail:
            status = f"⚠️ {ok}/{total} 账号成功，{fail} 个失败"
        else:
            status = f"✅ {ok}/{total} 账号全部成功"
        lines.extend(
            [
                f"*爬取状态：{status}*",
                f"*新增文章：{crawl_stats.get('new_articles', 0)} 篇*",
            ]
        )

    report = '\n'.join(lines)

    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        with open(output_path, 'w', encoding='utf-8') as f:
            f.write(report)
        print(f"报告已保存: {output_path}")

    return report


def _format_article(
    index: int,
    article: dict,
    result: dict | None,
    model_name: str | None = None,
) -> List[str]:
    if result is None:
        return []
    if not model_name:
        model_name = resolve_model()  # 唯一来源见 scripts/llm_config.py
    """格式化文章详情"""
    lines = []

    title = article.get('title', '无标题')
    author = article.get('author', '未知')
    url = _article_url(article)
    word_count = len(article.get('content', ''))
    word_suffix = (
        '（摘要，未能取到全文）' if article.get('content_source') == 'excerpt' else ''
    )

    lines.append(f"#### {index}. {title}")
    lines.append("")
    lines.append(f"- **作者**：{author}")
    lines.append(f"- **链接**：{url}")
    lines.append(f"- **字数**：{word_count} 字{word_suffix}")

    # 降级说明：转载/汇编被封顶时要写清楚，否则读者会问「这篇看着挺好为什么不在必读」
    if result.get('demoted') == 'reprint':
        lines.append("- **降级**：转载/汇编类，封顶「值得关注」")

    # 显示评分信息
    scores = result.get('scores')
    if scores:
        lines.append(
            f"- **评分**：{scores.get('total', 0)} 分（内容{scores.get('content_depth', 0)}+关键词{scores.get('keywords', 0)}+作者{scores.get('author_bonus', 0)}+归类{scores.get('category', 0)}+观点{scores.get('core_points', 0)}+标题{scores.get('title_quality', 0)}）"
        )

    analysis = result.get('analysis')
    if analysis:
        # 相关股票
        stocks = analysis.get('related_stocks', [])
        if stocks:
            lines.append(f"- **相关股票**：{', '.join(stocks)}")

        lines.append("")
        lines.append(f"**{model_name} 分析：**")
        lines.append("")

        # 主题归类
        lines.append(f"- **主题归类**：{analysis.get('category', '其他')}")

        # 核心观点
        core_points = analysis.get('core_points', [])
        if core_points:
            lines.append("")
            lines.append("**核心观点：**")
            for j, point in enumerate(core_points[:5], 1):
                lines.append(f"  {j}. {point}")

        # 深度分析
        da = analysis.get('deep_analysis', {})
        if da:
            lines.append("")
            lines.append("**深度评价（价值投资视角）：**")

            bq = da.get('business_quality', '')
            if bq:
                lines.append("")
                lines.append("📍 **商业模式**")
                lines.append(f"  {bq}")

            mgmt = da.get('management', '')
            if mgmt:
                lines.append("")
                lines.append("👔 **管理层**")
                lines.append(f"  {mgmt}")

            risks = da.get('key_risks', '')
            if risks:
                lines.append("")
                lines.append("⚠️ **关键风险**")
                lines.append(f"  {risks}")

            cp = da.get('competitive_position', '')
            if cp:
                lines.append("")
                lines.append("🏔️ **竞争格局**")
                lines.append(f"  {cp}")

            outlook = da.get('outlook', '')
            if outlook:
                lines.append("")
                lines.append("🔭 **后续关注**")
                lines.append(f"  {outlook}")

        # 一句话总结
        summary = analysis.get('summary', '')
        if summary:
            lines.append("")
            lines.append(f"**总结**：{summary}")

    lines.append("")
    lines.append("---")
    lines.append("")

    return lines


def _format_article_brief(index: int, article: dict, result: dict | None) -> List[str]:
    if result is None:
        return []
    """格式化文章简要信息"""
    lines = []

    title = article.get('title', '无标题')
    author = article.get('author', '未知')
    url = _article_url(article)

    lines.append(f"{index}. [{title}]({url})（{author}）")

    if not result.get('quality_passed'):
        lines.append(f"   - ⚠️ {', '.join(result.get('issues', []))}")
    elif result.get('demoted') == 'pnl_showoff':
        lines.append('   - ⚠️ 晒收益/账户流水，已降到参考')
    elif result.get('demoted') == 'reprint':
        lines.append('   - ⚠️ 转载/汇编，已降到值得关注')

    return lines


if __name__ == '__main__':
    # 测试
    analyzer = ArticleAnalyzer()

    test_article = {
        'title': '中海油估值分析',
        'author': 'czy710',
        'user_id': '6308001210',
        'article_id': '123456',
        'content': '2024年布油均价80美元下，中海油估值分析...' * 100,
    }

    result = analyzer.analyze_article(test_article)
    print(json.dumps(result, ensure_ascii=False, indent=2))
