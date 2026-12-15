"""Настройки движка модерации (этап 4, shadow mode).

Все пороги и баллы предварительные и настраиваемые; движок НЕ применяет
санкции — только оценивает риск и сохраняет вердикт.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Версия правил (для отчётов/статистики; при изменении правил увеличить)
RULES_VERSION = "1"

# Предварительные пороги категорий риска (баллы)
DEFAULT_MEDIUM_THRESHOLD = 8
DEFAULT_HIGH_THRESHOLD = 16

# Окно повеления участника (секунды)
DEFAULT_FLOOD_WINDOW = 60
DEFAULT_FLOOD_MAX_MESSAGES = 8
DEFAULT_LINK_FLOOD_WINDOW = 300
DEFAULT_LINK_FLOOD_MAX_LINKS = 5
DEFAULT_NEAR_DUP_WINDOW = 600
DEFAULT_NEAR_DUP_MIN = 3

# Отключение правил без изменения кода: env-переменная
# GUARDIANBOT_DISABLED_RULES=flood,links_mass  (через запятую)
# Плюс таблица moderation_rule_overrides в БД (приоритет выше env).
ENV_DISABLED_RULES = "GUARDIANBOT_DISABLED_RULES"


@dataclass(frozen=True)
class RuleSpec:
    """Описание правила обнаружения."""

    rule_id: str
    title: str
    description: str
    condition: str
    points: int
    category: str = "general"
    enabled: bool = True


# Первоначальные правила (порядок = порядок вывода в /moderation_rules)
RULES: tuple[RuleSpec, ...] = (
    RuleSpec(
        rule_id="repeat_message",
        title="Повторяющиеся сообщения",
        description="Тот же текст (нормализованный sha256) уже встречался от этого участника в этом чате.",
        condition="message_hashes.repeat_count >= 2 (повтор текста в чате от пользователя)",
        points=2,
        category="repeat",
    ),
    RuleSpec(
        rule_id="repeat_message_series",
        title="Серия повторов",
        description="Многократный повтор одного и того же текста (repeat_count >= 3) — спам-серия.",
        condition="message_hashes.repeat_count >= 3",
        points=5,
        category="repeat",
    ),
    RuleSpec(
        rule_id="near_duplicate",
        title="Повторы с незначительными изменениями",
        description="Несколько сообщений с почти одинаковым текстом (несколько разных хешей с высоким сходством) за короткое окно.",
        condition=">= 3 сообщений с сходством >= 0.8 за 10 минут (в т.ч. разные варианты текста)",
        points=5,
        category="repeat",
    ),
    RuleSpec(
        rule_id="flood",
        title="Флуд (частая отправка)",
        description="Слишком много сообщений за короткий период.",
        condition=f">= {DEFAULT_FLOOD_MAX_MESSAGES} сообщений за {DEFAULT_FLOOD_WINDOW} секунд",
        points=6,
        category="behavior",
    ),
    RuleSpec(
        rule_id="links_mass",
        title="Массовая отправка ссылок",
        description="Участник отправляет много ссылок за короткий период.",
        condition=f">= {DEFAULT_LINK_FLOOD_MAX_LINKS} ссылок за {DEFAULT_LINK_FLOOD_WINDOW} секунд",
        points=5,
        category="links",
    ),
    RuleSpec(
        rule_id="links_multi_in_message",
        title="Несколько ссылок в одном сообщении",
        description="Сообщение содержит несколько ссылок (с возможным повтором).",
        condition="link_count >= 2 в одном сообщении",
        points=3,
        category="links",
    ),
    RuleSpec(
        rule_id="links_many_in_message",
        title="Много ссылок в одном сообщении",
        description="Сообщение содержит много ссылок (спам-рассылка ссылок).",
        condition="link_count >= 5 в одном сообщении",
        points=5,
        category="links",
    ),
    RuleSpec(
        rule_id="suspicious_domain",
        title="Подозрительный домен",
        description="Ссылка ведёт на домен из списка подозрительных (сокращатели, типичные спам-зоны, ссылки с @-обфускацией).",
        condition="хост ссылки в списке подозрительных доменов/зон",
        points=4,
        category="links",
    ),
    RuleSpec(
        rule_id="mentions_mass",
        title="Массовые упоминания",
        description="Сообщение содержит много упоминаний пользователей.",
        condition="mention_count >= 5",
        points=4,
        category="mentions",
    ),
    RuleSpec(
        rule_id="mentions_many",
        title="Очень много упоминаний",
        description="Сообщение содержит очень много упоминаний (массовый пинг).",
        condition="mention_count >= 10",
        points=6,
        category="mentions",
    ),
    RuleSpec(
        rule_id="self_promo",
        title="Навязчивая самореклама",
        description="Сообщение содержит рекламные/призывные маркеры (подпишись, переходи, канал, промокод и т.п.) в сочетании со ссылкой или упоминанием.",
        condition="рекламный маркер + (ссылка или упоминание)",
        points=3,
        category="promo",
    ),
    RuleSpec(
        rule_id="self_promo_repeat",
        title="Однотипные предложения",
        description="Повторяющиеся рекламные сообщения от одного участника (разные тексты с рекламными маркерами за короткое окно).",
        condition=">= 3 сообщений с рекламными маркерами за 10 минут",
        points=4,
        category="promo",
    ),
    RuleSpec(
        rule_id="user_history",
        title="История поведения участника",
        description="У участника уже были обнаружения в этом чате (повторные), либо высокий сумарный риск в истории.",
        condition="предыдущих medium/high обнаружений в чате >= 1",
        points=2,
        category="history",
    ),
)

RULES_BY_ID: dict[str, RuleSpec] = {r.rule_id: r for r in RULES}


@dataclass(frozen=True)
class ModerationConfig:
    """Конфигурация оценки риска (изменяемая без изменения кода)."""

    medium_threshold: int = DEFAULT_MEDIUM_THRESHOLD
    high_threshold: int = DEFAULT_HIGH_THRESHOLD
    flood_window: int = DEFAULT_FLOOD_WINDOW
    flood_max_messages: int = DEFAULT_FLOOD_MAX_MESSAGES
    link_flood_window: int = DEFAULT_LINK_FLOOD_WINDOW
    link_flood_max_links: int = DEFAULT_LINK_FLOOD_MAX_LINKS
    near_dup_window: int = DEFAULT_NEAR_DUP_WINDOW
    near_dup_min: int = DEFAULT_NEAR_DUP_MIN
    disabled_rules: frozenset[str] = field(default_factory=frozenset)
    mode: str = "shadow"  # всегда shadow: санкции не применяются


DEFAULT_CONFIG = ModerationConfig()


def risk_level(score: int, config: ModerationConfig = DEFAULT_CONFIG) -> str:
    if score >= config.high_threshold:
        return "high"
    if score >= config.medium_threshold:
        return "medium"
    return "low"
