-- GuardianBot stage 3: members/messages accounting
-- Migration 001: base schema

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Участники Telegram (обновляются при каждом сообщении/команде отправителя)
CREATE TABLE IF NOT EXISTS members (
    user_id           BIGINT PRIMARY KEY,
    username          TEXT,
    first_name        TEXT,
    last_name         TEXT,
    first_seen_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_activity_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    message_count     INTEGER NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'restricted', 'banned', 'left'))
);

CREATE INDEX IF NOT EXISTS idx_members_last_activity_at ON members (last_activity_at);
CREATE INDEX IF NOT EXISTS idx_members_first_seen_at ON members (first_seen_at);

-- Сообщения из групп (только метаданные и признаки для будущей модерации;
-- полный текст по умолчанию НЕ хранится — только sha256 нормализованного текста
-- для обнаружения повторов и короткий фрагмент для отладки при необходимости).
CREATE TABLE IF NOT EXISTS messages (
    id                BIGSERIAL PRIMARY KEY,
    message_id        BIGINT NOT NULL,
    chat_id           BIGINT NOT NULL,
    user_id           BIGINT,
    date              TIMESTAMPTZ NOT NULL,
    message_type      TEXT NOT NULL DEFAULT 'text'
        CHECK (message_type IN ('text', 'photo', 'video', 'document', 'audio', 'voice',
                                'sticker', 'animation', 'location', 'contact', 'poll', 'other')),
    has_links         BOOLEAN NOT NULL DEFAULT FALSE,
    has_mentions      BOOLEAN NOT NULL DEFAULT FALSE,
    has_forward       BOOLEAN NOT NULL DEFAULT FALSE,
    text_length       INTEGER NOT NULL DEFAULT 0,
    text_sha256       CHAR(64),
    is_duplicate      BOOLEAN NOT NULL DEFAULT FALSE,
    duplicate_of      BIGINT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_chat_date ON messages (chat_id, date DESC);
CREATE INDEX IF NOT EXISTS idx_messages_user_date ON messages (user_id, date DESC);
CREATE INDEX IF NOT EXISTS idx_messages_date ON messages (date DESC);
CREATE INDEX IF NOT EXISTS idx_messages_text_sha256 ON messages (text_sha256);

-- Сводка повторов по (chat_id, user_id, text_sha256) — лёгкий поиск повторяющихся
-- сообщений без хранения текста.
CREATE TABLE IF NOT EXISTS message_hashes (
    chat_id        BIGINT NOT NULL,
    user_id        BIGINT NOT NULL,
    text_sha256    CHAR(64) NOT NULL,
    repeat_count   INTEGER NOT NULL DEFAULT 1,
    first_message_id BIGINT,
    last_message_id  BIGINT,
    first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (chat_id, user_id, text_sha256)
);
