"""Хранилище результатов модерации (PostgreSQL, таблица moderation_results) и статистика.

Движок модерации только сохраняет вердикты (shadow mode). Никакие исходные
таблицы учёта (members/messages/message_hashes/member_events) здесь не изменяются.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

SAVE_RESULT_SQL = (
    "INSERT INTO moderation_results "
    "(chat_id, message_id, user_id, message_db_id, risk_score, risk_level, matched_rules, "
    " signals, explanation, action, mode, signal_sha256, analyzed_at) "
    "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, 'none', 'shadow', $10, $11) "
    "ON CONFLICT (chat_id, message_id) DO NOTHING"
)


class ModerationStorage:
    """Сохранение результатов и административная статистика (только чтение)."""

    def __init__(self, database: Any) -> None:
        self._db = database

    # ---------------------------------------------------------------- write
    async def save_result(self, result: Any) -> bool:
        """Сохраняет вердикт. Повторная запись того же (chat_id, message_id) игнорируется."""
        import json

        await self._db.execute(
            SAVE_RESULT_SQL,
            int(result.chat_id),
            int(result.message_id),
            result.user_id,
            result.message_db_id,
            int(result.risk_score),
            result.risk_level,
            list(result.matched_rules),
            json.dumps(result.signals or {}, ensure_ascii=False),
            result.explanation or "",
            result.signal_sha256,
            result.analyzed_at,
        )
        return True

    async def load_rule_overrides(self) -> dict[str, bool]:
        """Отключение правил без изменения кода: rule_id -> enabled."""
        try:
            rows = await self._db.fetch("SELECT rule_id, enabled FROM moderation_rule_overrides")
        except Exception:  # noqa: BLE001 — таблица может ещё не существовать
            return {}
        return {str(r["rule_id"]): bool(r["enabled"]) for r in rows}

    async def set_rule_override(self, rule_id: str, enabled: bool) -> None:
        await self._db.execute(
            "INSERT INTO moderation_rule_overrides (rule_id, enabled, updated_at) "
            "VALUES ($1, $2, now()) "
            "ON CONFLICT (rule_id) DO UPDATE SET enabled = EXCLUDED.enabled, updated_at = now()",
            rule_id, bool(enabled),
        )

    # ---------------------------------------------------------------- read
    async def previous_risk(self, chat_id: int, user_id: Optional[int]) -> int:
        """Сколько у пользователя в чате уже было обнаружений medium/high за 30 дней."""
        if user_id is None:
            return 0
        value = await self._db.fetchval(
            "SELECT count(*) FROM moderation_results "
            "WHERE chat_id = $1 AND user_id = $2 AND risk_level IN ('medium', 'high') "
            "AND analyzed_at >= now() - interval '30 days'",
            int(chat_id), int(user_id),
        )
        return int(value or 0)

    async def get_user_history(self, chat_id: int, user_id: Optional[int]) -> dict[str, int]:
        if user_id is None:
            return {}
        row = await self._db.fetchrow(
            "SELECT count(*) AS total, "
            " count(*) FILTER (WHERE risk_level = 'medium') AS medium, "
            " count(*) FILTER (WHERE risk_level = 'high') AS high "
            "FROM moderation_results "
            "WHERE chat_id = $1 AND user_id = $2 AND analyzed_at >= now() - interval '30 days'",
            int(chat_id), int(user_id),
        )
        if row is None:
            return {}
        return {"total": int(row["total"]), "medium": int(row["medium"]), "high": int(row["high"])}

    async def collect_stats(self, days: int = 7) -> "ModerationStats":
        days = max(1, min(int(days), 365))
        interval = f"{days} days"
        total = int(await self._db.fetchval("SELECT count(*) FROM moderation_results") or 0)
        low = int(await self._db.fetchval("SELECT count(*) FROM moderation_results WHERE risk_level = 'low'") or 0)
        medium = int(await self._db.fetchval("SELECT count(*) FROM moderation_results WHERE risk_level = 'medium'") or 0)
        high = int(await self._db.fetchval("SELECT count(*) FROM moderation_results WHERE risk_level = 'high'") or 0)
        with_signals = int(await self._db.fetchval(
            "SELECT count(*) FROM moderation_results WHERE coalesce(array_length(matched_rules, 1), 0) > 0"
        ) or 0)
        flagged_today = int(await self._db.fetchval(
            "SELECT count(*) FROM moderation_results WHERE risk_level IN ('medium','high') "
            "AND analyzed_at >= now() - interval '24 hours'"
        ) or 0)
        flagged_period = int(await self._db.fetchval(
            f"SELECT count(*) FROM moderation_results WHERE risk_level IN ('medium','high') "
            f"AND analyzed_at >= now() - interval '{interval}'"
        ) or 0)
        by_rule_rows = await self._db.fetch(
            f"SELECT unnest(matched_rules) AS rule_id, count(*) AS cnt FROM moderation_results "
            f"WHERE analyzed_at >= now() - interval '{interval}' GROUP BY 1 ORDER BY 2 DESC, 1"
        )
        by_level_rows = await self._db.fetch(
            f"SELECT risk_level, count(*) AS cnt FROM moderation_results "
            f"WHERE analyzed_at >= now() - interval '{interval}' GROUP BY 1"
        )
        last_at = await self._db.fetchval("SELECT max(analyzed_at) FROM moderation_results")
        return ModerationStats(
            days=days,
            total=total,
            low=low,
            medium=medium,
            high=high,
            with_signals=with_signals,
            flagged_today=flagged_today,
            flagged_period=flagged_period,
            by_rule={str(r["rule_id"]): int(r["cnt"]) for r in by_rule_rows},
            by_level={str(r["risk_level"]): int(r["cnt"]) for r in by_level_rows},
            last_analyzed_at=last_at,
        )


@dataclass(frozen=True)
class ModerationStats:
    days: int
    total: int
    low: int
    medium: int
    high: int
    with_signals: int
    flagged_today: int
    flagged_period: int
    by_rule: dict[str, int] = field(default_factory=dict)
    by_level: dict[str, int] = field(default_factory=dict)
    last_analyzed_at: Optional[datetime] = None


def _fmt_dt(value: Optional[datetime]) -> str:
    if value is None:
        return "—"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


class ModerationAdmin:
    """Административные команды модерации: /moderation, /moderation_stats, /moderation_rules."""

    def __init__(self, engine: Any, storage: Any) -> None:
        self._engine = engine
        self._storage = storage

    async def refresh(self) -> None:
        await self._engine.refresh_overrides()

    async def render_status(self) -> str:
        await self.refresh()
        eng = self._engine
        cfg = eng.config
        active = len(eng.enabled_rules())
        total = len(eng.rules_report())
        return "\n".join([
            "🛡 <b>GuardianBot — движок модерации</b>",
            "",
            f"Режим: <b>{eng.mode}</b> (наблюдение; автоматические санкции отключены)",
            f"Правил активно: {active} из {total}",
            f"Пороги риска: средний ≥ {cfg.medium_threshold}, высокий ≥ {cfg.high_threshold}",
            f"Окно флуда: {cfg.flood_window} с (≥ {cfg.flood_max_messages} сообщений)",
            f"Окно ссылок: {cfg.link_flood_window} с (≥ {cfg.link_flood_max_links} ссылок)",
            f"Окно похожих текстов: {cfg.near_dup_window} с (≥ {cfg.near_dup_min} сообщений)",
            f"Отключённые правила: {', '.join(sorted(eng.disabled_rules())) or 'нет'}",
            "Действия: только сохранение результатов в moderation_results (таблица отдельная; "
            "учёт сообщений/участников не изменяется).",
        ])

    async def render_stats(self, days: int = 7) -> str:
        await self.refresh()
        st = await self._storage.collect_stats(days)
        lines = [
            f"📊 <b>GuardianBot — статистика модерации</b> (режим: {self._engine.mode})",
            "",
            f"Всего проанализировано: {st.total}",
            f"Низкий риск: {st.low}",
            f"Средний риск: {st.medium}",
            f"Высокий риск: {st.high}",
            f"Сообщений с признаками: {st.with_signals}",
            f"Обнаружения medium/high за 24 ч: {st.flagged_today}",
            f"Обнаружения medium/high за {st.days} дн.: {st.flagged_period}",
            f"Последний анализ: {_fmt_dt(st.last_analyzed_at)}",
        ]
        if st.by_rule:
            lines.append("")
            lines.append(f"Срабатывания правил за {st.days} дн.:")
            titles = {r["rule_id"]: r["title"] for r in self._engine.rules_report()}
            for rid, cnt in st.by_rule.items():
                lines.append(f"• {rid} ({titles.get(rid, rid)}): {cnt}")
        if st.by_level:
            lines.append("")
            lines.append(f"По уровням за {st.days} дн.: " + ", ".join(
                f"{lvl}={st.by_level.get(lvl, 0)}" for lvl in ("low", "medium", "high")
            ))
        return "\n".join(lines)

    async def render_rules(self) -> str:
        await self.refresh()
        lines = [
            f"📋 <b>GuardianBot — правила модерации</b> (режим: {self._engine.mode})",
            "",
        ]
        for r in self._engine.rules_report():
            status = "вкл" if r["enabled"] else "выкл"
            lines.append(f"[{status}] <b>{r['rule_id']}</b> — {r['title']} (+{r['points']})")
            lines.append(f"    условие: {r['condition']}")
        lines.append("")
        lines.append("Отключение без изменения кода: env GUARDIANBOT_DISABLED_RULES=rule1,rule2 "
                     "или таблица moderation_rule_overrides (rule_id, enabled=false).")
        return "\n".join(lines)
