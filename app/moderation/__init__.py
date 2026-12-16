"""Движок модерации GuardianBot (этап 4, shadow mode)."""

from app.moderation.config import (
    DEFAULT_CONFIG,
    RULES,
    RULES_BY_ID,
    RULES_VERSION,
    ModerationConfig,
    RuleSpec,
    risk_level,
)
from app.moderation.engine import (
    MessageInput,
    ModerationEngine,
    ModerationResult,
    RuleHit,
    load_moderation_config,
    parse_disabled_rules,
)
from app.moderation.links import LinkRecord, analyze_links, classify_host, extract_urls, host_of, link_host
from app.moderation.signals import is_near_duplicate, max_similarity, promo_hits, similarity
from app.moderation.storage import ModerationAdmin, ModerationStats, ModerationStorage

__all__ = [
    "DEFAULT_CONFIG",
    "LinkRecord",
    "MessageInput",
    "ModerationAdmin",
    "ModerationConfig",
    "ModerationEngine",
    "ModerationResult",
    "ModerationStats",
    "ModerationStorage",
    "RULES",
    "RULES_BY_ID",
    "RULES_VERSION",
    "RuleHit",
    "RuleSpec",
    "analyze_links",
    "classify_host",
    "extract_urls",
    "host_of",
    "is_near_duplicate",
    "load_moderation_config",
    "max_similarity",
    "parse_disabled_rules",
    "promo_hits",
    "risk_level",
    "similarity",
]
