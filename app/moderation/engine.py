"""Движок модерации (этап 4): анализ признаков, оценка риска, shadow mode.

Правила работы:
  - движок НИЧЕГО не удаляет и не меняет: ни сообщения, ни статусы участников,
    ни счётчики учёта (members/messages/message_hashes/member_events);
  - результат анализа (риск-балл, признаки, объяснение, время) сохраняется в
    отдельную таблицу moderation_results через ModerationStorage;
  - ошибка БД при сохранении результата не ломает учёт сообщений, логируется и
    не приводит к санкциям (движок в shadow mode);
  - отдельные правила отключаются через env GUARDIANBOT_DISABLED_RULES и/или
    таблицу moderation_rule_overrides без изменения кода;
  - пороги и баллы — предварительные, настраиваются в ModerationConfig.

Состояние поведения участника (окно флуда/ссылок/похожих текстов) хранится
только в памяти процесса (dict + asyncio.Lock на пару chat_id/user_id); в БД
не пишется. Текст сообщений в БД не хранится; полный текст живёт только в
памяти окна и ограничен по размеру.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.moderation.config import (
    DEFAULT_CONFIG,
    ENV_DISABLED_RULES,
    RULES_BY_ID,
    RULES_VERSION,
    ModerationConfig,
    RuleSpec,
    risk_level,
)
from app.moderation.links import analyze_links
from app.moderation.signals import is_near_duplicate, normalize_for_similarity, promo_hits

logger = logging.getLogger("guardianbot.moderation")

# Ограничение памяти на участника
_MAX_STORED_TIMES = 200
# Максимальная длина сохраняемого в памяти образца текста (для сравнения похожих)
_MAX_SAMPLE_CHARS = 512
# Максимум участников с состоянием в памяти (защита от роста памяти)
_MAX_TRACKED_USERS = 5000

LEVEL_RU = {"high": "высокий", "medium": "средний", "low": "низкий"}


@dataclass
class UserState:
    """Состояние поведения участника в чате (временные метки + нормализованные тексты)."""

    window_start: datetime
    last_activity: datetime
    message_times: list[datetime] = field(default_factory=list)
    link_times: list[tuple[datetime, int]] = field(default_factory=list)      # (время, число ссылок)
    mention_times: list[tuple[datetime, int]] = field(default_factory=list)   # (время, число упоминаний)
    hashes: list[tuple[datetime, str]] = field(default_factory=list)          # (время, sha256)
    text_samples: list[tuple[datetime, str]] = field(default_factory=list)    # (время, норм. текст) — только в памяти
    promo_times: list[datetime] = field(default_factory=list)

    def prune(self, now: datetime, window_seconds: int) -> None:
        cutoff = now - timedelta(seconds=window_seconds)
        self.message_times = [t for t in self.message_times if t >= cutoff][-_MAX_STORED_TIMES:]
        self.link_times = [(t, n) for t, n in self.link_times if t >= cutoff]
        self.mention_times = [(t, n) for t, n in self.mention_times if t >= cutoff]
        self.hashes = [(t, h) for t, h in self.hashes if t >= cutoff][-_MAX_STORED_TIMES:]
        self.text_samples = [(t, s) for t, s in self.text_samples if t >= cutoff][-_MAX_STORED_TIMES:]
        self.promo_times = [t for t in self.promo_times if t >= cutoff][-_MAX_STORED_TIMES:]


@dataclass(frozen=True)
class MessageInput:
    """Входные данные для анализа одного сообщения (без сохранения полного текста в БД)."""

    chat_id: int
    message_id: int
    user_id: Optional[int]
    text: Optional[str]
    date: datetime
    message_db_id: Optional[int] = None
    link_count: int = 0
    mention_count: int = 0
    has_links: bool = False
    has_mentions: bool = False
    has_forward: bool = False
    message_type: str = "text"
    text_sha256: Optional[str] = None
    entities: list[Any] = field(default_factory=list)


@dataclass(frozen=True)
class RuleHit:
    rule_id: str
    points: int
    explanation: str
    signal: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ModerationResult:
    chat_id: int
    message_id: int
    user_id: Optional[int]
    message_db_id: Optional[int]
    risk_score: int
    risk_level: str
    matched_rules: tuple[str, ...]
    signals: dict[str, Any]
    explanation: str
    analyzed_at: datetime
    action: str = "none"
    mode: str = "shadow"
    signal_sha256: Optional[str] = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "chat_id": self.chat_id,
            "message_id": self.message_id,
            "user_id": self.user_id,
            "message_db_id": self.message_db_id,
            "risk_score": self.risk_score,
            "risk_level": self.risk_level,
            "matched_rules": list(self.matched_rules),
            "signals": self.signals,
            "explanation": self.explanation,
            "analyzed_at": self.analyzed_at.isoformat(),
            "action": self.action,
            "mode": self.mode,
            "signal_sha256": self.signal_sha256,
        }


def parse_disabled_rules(raw: str | None) -> frozenset[str]:
    if not raw:
        return frozenset()
    return frozenset(p.strip() for p in raw.replace(";", ",").split(",") if p.strip())


def compute_signal_sha256(chat_id: int, message_id: int, user_id: Optional[int]) -> str:
    """Псевдоним сообщения для статистики/отладки (не содержит текста)."""
    raw = f"{chat_id}:{message_id}:{user_id}".encode()
    return hashlib.sha256(raw).hexdigest()


def _ensure_utc(dt: Optional[datetime]) -> datetime:
    if dt is None:
        return datetime.now(timezone.utc)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class ModerationEngine:
    """Движок модерации: правила -> баллы -> уровень риска -> результат (shadow)."""

    def __init__(
        self,
        config: ModerationConfig = DEFAULT_CONFIG,
        storage: Any = None,
    ) -> None:
        self._config = config
        self._storage = storage
        self._states: dict[tuple[int, int], UserState] = {}
        self._locks: dict[tuple[int, int], asyncio.Lock] = {}
        self._overrides_disabled: frozenset[str] = frozenset()
        self._overrides_loaded = False

    # ------------------------------------------------------------------ config
    @property
    def config(self) -> ModerationConfig:
        return self._config

    @property
    def mode(self) -> str:
        return "shadow"

    def set_storage(self, storage: Any) -> None:
        self._storage = storage

    def disabled_rules(self) -> frozenset[str]:
        return self._config.disabled_rules | self._overrides_disabled

    def enabled_rules(self) -> dict[str, RuleSpec]:
        disabled = self.disabled_rules()
        return {r.rule_id: r for r in RULES_BY_ID.values() if r.enabled and r.rule_id not in disabled}

    async def refresh_overrides(self) -> None:
        """Загружает moderation_rule_overrides из БД (если storage умеет) — без перезапуска."""
        self._overrides_loaded = True
        if self._storage is None:
            return
        loader = getattr(self._storage, "load_rule_overrides", None)
        if loader is None:
            return
        try:
            overrides = await loader()
        except Exception:  # noqa: BLE001 — не ломаем движок из-за ошибки чтения настроек
            logger.warning("Failed to load moderation rule overrides", exc_info=True)
            return
        self._overrides_disabled = frozenset(rid for rid, enabled in overrides.items() if not enabled)

    async def _ensure_overrides_loaded(self) -> None:
        if not self._overrides_loaded:
            await self.refresh_overrides()

    # ------------------------------------------------------------------ main
    async def analyze(
        self,
        msg: MessageInput,
        *,
        repeat_count: int = 1,
        is_duplicate: bool = False,
        user_history: Optional[dict[str, int]] = None,
        persist: bool = True,
    ) -> ModerationResult:
        """Анализирует сообщение и (по умолчанию) сохраняет результат в БД.

        Возвращает ModerationResult даже при ошибке сохранения (shadow, без санкций).
        """
        await self._ensure_overrides_loaded()
        res = await self._evaluate(
            msg, repeat_count=repeat_count, is_duplicate=is_duplicate, user_history=user_history,
        )
        if persist:
            await self._safe_save(res)
        return res

    async def _safe_save(self, res: ModerationResult) -> bool:
        if self._storage is None:
            return False
        saver = getattr(self._storage, "save_result", None)
        if saver is None:
            return False
        try:
            ok = await saver(res)
            return bool(ok)
        except Exception:  # noqa: BLE001 — ошибка БД не должна ломать учёт/бота
            logger.error(
                "Moderation result save failed (shadow, no action): chat_id=%s message_id=%s",
                res.chat_id, res.message_id, exc_info=True,
            )
            return False

    async def _evaluate(
        self,
        msg: MessageInput,
        *,
        repeat_count: int,
        is_duplicate: bool,
        user_history: Optional[dict[str, int]],
    ) -> ModerationResult:
        now = _ensure_utc(msg.date)
        config = self._config
        disabled = self.disabled_rules()

        raw_text = msg.text or ""
        norm_text = normalize_for_similarity(raw_text)
        text_sha = msg.text_sha256 or (hashlib.sha256(norm_text.encode("utf-8")).hexdigest() if norm_text else None)
        links = analyze_links(raw_text, msg.entities)
        link_count = max(int(msg.link_count or 0), len({l.url for l in links if l.url}))
        mention_count = int(msg.mention_count or 0)
        suspicious_links = [l for l in links if l.suspicious]
        hosts = [l.host for l in links if l.host]

        if msg.user_id is None:
            return self._build_result(
                msg, now, config, hits=[], link_count=link_count, mention_count=mention_count,
                hosts=hosts, suspicious_links=suspicious_links, prompt=None, promo=[], repeat_count=repeat_count,
                is_duplicate=is_duplicate, disabled=disabled,
            )

        lock = self._get_lock(msg.chat_id, msg.user_id)
        async with lock:
            state = self._ensure_state(msg.chat_id, msg.user_id, now)
            win = max(config.flood_window, config.link_flood_window, config.near_dup_window)
            state.prune(now, win)
            promo = promo_hits(raw_text)
            # Текущее сообщение учитывается в окне только для оценки; в состояние
            # добавляется после успешного анализа, чтобы прерванная запись вердикта
            # (и повторная доставка) не искажала историю.
            state.message_times.append(now)
            if link_count > 0:
                state.link_times.append((now, link_count))
            if mention_count > 0:
                state.mention_times.append((now, mention_count))
            if norm_text:
                state.text_samples.append((now, norm_text[:_MAX_SAMPLE_CHARS]))
                state.hashes.append((now, text_sha or ""))
            if promo:
                state.promo_times.append(now)
            try:
                result = self._evaluate_locked(
                    msg, now, config, disabled, state,
                    raw_text=raw_text, norm_text=norm_text, text_sha=text_sha, links=links,
                    link_count=link_count, mention_count=mention_count, suspicious_links=suspicious_links,
                    hosts=hosts, promo=promo, repeat_count=repeat_count, is_duplicate=is_duplicate,
                    user_history=user_history,
                )
            except Exception:
                state.prune(now, 0)
                raise
            state.last_activity = now
            return result

    def _evaluate_locked(
        self, msg: MessageInput, now: datetime, config: ModerationConfig, disabled: frozenset[str],
        state: UserState, *, raw_text: str, norm_text: str, text_sha: Optional[str],
        links: list, link_count: int, mention_count: int, suspicious_links: list, hosts: list,
        promo: list, repeat_count: int, is_duplicate: bool, user_history: Optional[dict[str, int]],
    ) -> ModerationResult:
        if True:
            hits: list[RuleHit] = []

            # --- повторы точного текста (по истории message_hashes)
            if "repeat_message" not in disabled and repeat_count >= 2:
                hits.append(RuleHit(
                    "repeat_message", RULES_BY_ID["repeat_message"].points,
                    f"Повтор текста: это сообщение с тем же текстом уже встречалось ({repeat_count} раз(а)).",
                    {"repeat_count": repeat_count},
                ))
            if "repeat_message_series" not in disabled and repeat_count >= 3:
                hits.append(RuleHit(
                    "repeat_message_series", RULES_BY_ID["repeat_message_series"].points,
                    f"Серия повторов: один и тот же текст отправлен {repeat_count} раз(а).",
                    {"repeat_count": repeat_count},
                ))

            # --- похожие сообщения (с незначительными изменениями) за окно
            if "near_duplicate" not in disabled and norm_text:
                cutoff = now - timedelta(seconds=config.near_dup_window)
                samples = [s for t, s in state.text_samples if t >= cutoff and s != norm_text]
                if samples:
                    near = sum(1 for s in samples if is_near_duplicate(norm_text, [s], threshold=0.8))
                    # точные повторы в окне тоже считаются сообщениями серии
                    near += sum(1 for t, s in state.text_samples if t >= cutoff and s == norm_text) - 1
                    if near + 1 >= config.near_dup_min:
                        hits.append(RuleHit(
                            "near_duplicate", RULES_BY_ID["near_duplicate"].points,
                            f"Похожие сообщения: {near + 1} сообщений с почти одинаковым текстом за короткое время.",
                            {"similar_messages_in_window": near + 1, "window_seconds": config.near_dup_window},
                        ))

            # --- флуд (разные сообщения; одинаковые тексты считаются правилом near_duplicate)
            if "flood" not in disabled:
                cutoff = now - timedelta(seconds=config.flood_window)
                recent = sum(1 for t in state.message_times if t >= cutoff)
                if recent >= config.flood_max_messages:
                    distinct_texts = len({s for t, s in state.text_samples if t >= cutoff and s})
                    repetitive = bool(state.text_samples) and distinct_texts <= max(1, recent // 2)
                    hits.append(RuleHit(
                        "flood", RULES_BY_ID["flood"].points,
                        f"Флуд: {recent} сообщений за {config.flood_window} секунд"
                        + (" (в основном однотипные)." if repetitive else "."),
                        {"messages_in_window": recent, "window_seconds": config.flood_window,
                         "distinct_texts": distinct_texts, "repetitive": repetitive},
                    ))

            # --- массовая отправка ссылок
            if "links_mass" not in disabled:
                cutoff = now - timedelta(seconds=config.link_flood_window)
                links_in_window = sum(n for t, n in state.link_times if t >= cutoff)
                if links_in_window >= config.link_flood_max_links:
                    hits.append(RuleHit(
                        "links_mass", RULES_BY_ID["links_mass"].points,
                        f"Массовая отправка ссылок: {links_in_window} ссылок за {config.link_flood_window} секунд.",
                        {"links_in_window": links_in_window, "window_seconds": config.link_flood_window},
                    ))

            # --- несколько/много ссылок в одном сообщении
            if "links_multi_in_message" not in disabled and link_count >= 2:
                hits.append(RuleHit(
                    "links_multi_in_message", RULES_BY_ID["links_multi_in_message"].points,
                    f"Несколько ссылок в одном сообщении: {link_count}.",
                    {"link_count": link_count},
                ))
            if "links_many_in_message" not in disabled and link_count >= 5:
                hits.append(RuleHit(
                    "links_many_in_message", RULES_BY_ID["links_many_in_message"].points,
                    f"Много ссылок в одном сообщении: {link_count}.",
                    {"link_count": link_count},
                ))

            # --- подозрительные домены
            if "suspicious_domain" not in disabled and suspicious_links:
                reasons = sorted({l.reason for l in suspicious_links if l.reason})
                hits.append(RuleHit(
                    "suspicious_domain", RULES_BY_ID["suspicious_domain"].points,
                    f"Подозрительный домен: {len(suspicious_links)} из {max(len(links), 1)} ссылок ({'; '.join(reasons)[:200]}).",
                    {"suspicious_link_count": len(suspicious_links), "hosts": hosts[:10]},
                ))

            # --- массовые упоминания
            if "mentions_mass" not in disabled and mention_count >= 5:
                hits.append(RuleHit(
                    "mentions_mass", RULES_BY_ID["mentions_mass"].points,
                    f"Массовые упоминания: {mention_count} упоминаний пользователей в одном сообщении.",
                    {"mention_count": mention_count},
                ))
            if "mentions_many" not in disabled and mention_count >= 10:
                hits.append(RuleHit(
                    "mentions_many", RULES_BY_ID["mentions_many"].points,
                    f"Очень много упоминаний: {mention_count}.",
                    {"mention_count": mention_count},
                ))

            # --- самореклама: только маркер + ссылка/упоминание (одного слова недостаточно)
            link_or_mention = bool(msg.has_links or link_count > 0 or msg.has_mentions or mention_count > 0)
            if "self_promo" not in disabled and promo and link_or_mention:
                hits.append(RuleHit(
                    "self_promo", RULES_BY_ID["self_promo"].points,
                    f"Навязчивая самореклама: рекламные маркеры ({', '.join(promo[:3])}) в сочетании со ссылкой/упоминанием.",
                    {"promo_markers": promo[:5], "has_links": link_count > 0, "has_mentions": mention_count > 0},
                ))
            if "self_promo_repeat" not in disabled and promo:
                cutoff = now - timedelta(seconds=config.near_dup_window)
                promo_recent = sum(1 for t in state.promo_times if t >= cutoff)
                if promo_recent >= 3:
                    hits.append(RuleHit(
                        "self_promo_repeat", RULES_BY_ID["self_promo_repeat"].points,
                        f"Однотипные предложения: {promo_recent} рекламных сообщений за короткое время.",
                        {"promo_messages_in_window": promo_recent, "window_seconds": config.near_dup_window},
                    ))

            # --- история поведения участника
            if "user_history" not in disabled and user_history:
                prev_med = int(user_history.get("medium", 0) or 0) + int(user_history.get("high", 0) or 0)
                if prev_med >= 1:
                    hits.append(RuleHit(
                        "user_history", RULES_BY_ID["user_history"].points,
                        f"История поведения: у участника уже было {prev_med} обнаружений выше низкого уровня в этом чате.",
                        {"previous_medium_high": prev_med, "previous_total": int(user_history.get("total", 0) or 0)},
                    ))

            return self._build_result(
                msg, now, config, hits=hits, link_count=link_count, mention_count=mention_count,
                hosts=hosts, suspicious_links=suspicious_links, prompt=None, promo=promo,
                repeat_count=repeat_count, is_duplicate=is_duplicate, disabled=disabled,
            )

    def _build_result(
        self,
        msg: MessageInput,
        now: datetime,
        config: ModerationConfig,
        *,
        hits: list[RuleHit],
        link_count: int,
        mention_count: int,
        hosts: list[str],
        suspicious_links: list[Any],
        prompt: Optional[list[str]],
        promo: list[str],
        repeat_count: int,
        is_duplicate: bool,
        disabled: frozenset[str],
    ) -> ModerationResult:
        matched = tuple(h.rule_id for h in hits)
        score = sum(h.points for h in hits)
        level = risk_level(score, config)
        if not hits:
            explanation = "Признаков не обнаружено (обычное сообщение)."
        else:
            explanations = "; ".join(h.explanation for h in hits)
            explanation = f"Риск {score} баллов ({LEVEL_RU.get(level, 'низкий')}): {explanations}"
        signals: dict[str, Any] = {
            "rules_version": RULES_VERSION,
            "rule_points": {h.rule_id: h.points for h in hits},
            "rule_explanations": {h.rule_id: h.explanation for h in hits},
            "link_count": link_count,
            "mention_count": mention_count,
            "hosts": hosts[:10],
            "suspicious_link_count": len(suspicious_links),
            "repeat_count": repeat_count,
            "is_duplicate": is_duplicate,
            "promo_markers": promo[:5],
            "disabled_rules": sorted(disabled),
            "mode": "shadow",
        }
        return ModerationResult(
            chat_id=msg.chat_id,
            message_id=msg.message_id,
            user_id=msg.user_id,
            message_db_id=msg.message_db_id,
            risk_score=score,
            risk_level=level,
            matched_rules=matched,
            signals=signals,
            explanation=explanation,
            analyzed_at=now,
            action="none",
            mode="shadow",
            signal_sha256=compute_signal_sha256(msg.chat_id, msg.message_id, msg.user_id),
        )

    # ------------------------------------------------------------------ state helpers
    def _ensure_state(self, chat_id: int, user_id: int, now: datetime) -> UserState:
        key = (int(chat_id), int(user_id))
        st = self._states.get(key)
        if st is None:
            if len(self._states) >= _MAX_TRACKED_USERS:
                self.cleanup_states(older_than_seconds=3600, now=now, force_one=True)
            st = UserState(window_start=now, last_activity=now)
            self._states[key] = st
        return st

    def _get_lock(self, chat_id: int, user_id: Optional[int]) -> asyncio.Lock:
        key = (int(chat_id), int(user_id) if user_id is not None else 0)
        lock = self._locks.get(key)
        if lock is None:
            if len(self._locks) > _MAX_TRACKED_USERS * 2:
                self._locks = {k: v for k, v in self._locks.items() if v.locked()}
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def cleanup_states(
        self, older_than_seconds: int = 86400, now: Optional[datetime] = None, force_one: bool = False,
    ) -> int:
        """Удаляет давно неактивные состояния участников (память). Возвращает число удалённых."""
        now = _ensure_utc(now)
        cutoff = now - timedelta(seconds=older_than_seconds)
        removed = 0
        for key in list(self._states.keys()):
            st = self._states[key]
            if st.last_activity < cutoff or (force_one and removed == 0):
                del self._states[key]
                self._locks.pop(key, None)
                removed += 1
        return removed

    # ------------------------------------------------------------------ diagnostics
    def rules_report(self) -> list[dict[str, Any]]:
        disabled = self.disabled_rules()
        out: list[dict[str, Any]] = []
        for r in RULES_BY_ID.values():
            out.append({
                "rule_id": r.rule_id,
                "title": r.title,
                "description": r.description,
                "condition": r.condition,
                "points": r.points,
                "category": r.category,
                "enabled": r.enabled and r.rule_id not in disabled,
            })
        return out


def load_moderation_config(overrides: Optional[dict[str, Any]] = None) -> ModerationConfig:
    """Собирает конфигурацию из env и опциональных переопределений (без изменения кода)."""
    overrides = overrides or {}
    disabled = set(parse_disabled_rules(os.getenv(ENV_DISABLED_RULES)))
    extra = overrides.get("disabled_rules") or ()
    disabled |= set(extra)

    def _int(key: str, default: int) -> int:
        value = overrides.get(key)
        if value is None:
            value = os.getenv(f"GUARDIANBOT_{key.upper()}")
        if value is None or value == "":
            return default
        try:
            return int(value)
        except (TypeError, ValueError):
            return default

    return ModerationConfig(
        medium_threshold=_int("medium_threshold", DEFAULT_CONFIG.medium_threshold),
        high_threshold=_int("high_threshold", DEFAULT_CONFIG.high_threshold),
        flood_window=_int("flood_window", DEFAULT_CONFIG.flood_window),
        flood_max_messages=_int("flood_max_messages", DEFAULT_CONFIG.flood_max_messages),
        link_flood_window=_int("link_flood_window", DEFAULT_CONFIG.link_flood_window),
        link_flood_max_links=_int("link_flood_max_links", DEFAULT_CONFIG.link_flood_max_links),
        near_dup_window=_int("near_dup_window", DEFAULT_CONFIG.near_dup_window),
        near_dup_min=_int("near_dup_min", DEFAULT_CONFIG.near_dup_min),
        disabled_rules=frozenset(disabled),
        mode="shadow",
    )
