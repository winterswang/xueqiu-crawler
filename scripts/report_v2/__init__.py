"""价值投资日报 V2.0 核心模块包（W-A 归属：schema / select / dedupe）。"""

from .schema import (
    ArticleResultV2,
    CATEGORY_DEEP_DIMENSIONS,
    DEMOTED_REASON_LABELS,
    from_article_result,
    load_report_v2_config,
    normalize_verifiable_facts,
)
from .select import (
    group_by_priority,
    no_must_read_reason,
    select_articles_v2,
    summarize_reference_items,
)
from .dedupe import (
    HEADER_RISK_POINTER,
    apply_dedupe_rules,
    apply_dedupe_rules_with_hits,
    clean_filler_text,
    compute_report_metrics,
    group_worth_reading_by_event,
    is_empty_spin_text,
    split_long_paragraph,
)

__all__ = [
    "ArticleResultV2",
    "CATEGORY_DEEP_DIMENSIONS",
    "DEMOTED_REASON_LABELS",
    "HEADER_RISK_POINTER",
    "apply_dedupe_rules",
    "apply_dedupe_rules_with_hits",
    "clean_filler_text",
    "compute_report_metrics",
    "from_article_result",
    "group_by_priority",
    "group_worth_reading_by_event",
    "is_empty_spin_text",
    "load_report_v2_config",
    "no_must_read_reason",
    "normalize_verifiable_facts",
    "select_articles_v2",
    "split_long_paragraph",
    "summarize_reference_items",
]
