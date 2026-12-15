-- GuardianBot stage 3: links/mentions/media metadata for moderation + retention helpers
-- Migration 003: moderation-ready message metadata

ALTER TABLE messages ADD COLUMN IF NOT EXISTS link_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS mention_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS links_preview TEXT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS mentions_preview TEXT;
ALTER TABLE messages ADD COLUMN IF NOT EXISTS media_file_id TEXT;

CREATE INDEX IF NOT EXISTS idx_messages_has_links ON messages (has_links) WHERE has_links;
CREATE INDEX IF NOT EXISTS idx_messages_is_duplicate ON messages (is_duplicate) WHERE is_duplicate;
CREATE INDEX IF NOT EXISTS idx_messages_chat_user_date ON messages (chat_id, user_id, date DESC);

-- Политика хранения (по умолчанию): метаданные сообщений — 30 дней,
-- сводка повторов (message_hashes) — 30 дней с последнего появления, участники — бессрочно.
-- Очистка выполняется SQL-функцией purge_old_data(), вызывается администратором/планировщиком.
CREATE OR REPLACE FUNCTION purge_old_data(retention_days INTEGER DEFAULT 30)
RETURNS TABLE(deleted_messages BIGINT, deleted_hashes BIGINT) AS $$
DECLARE
    cutoff TIMESTAMPTZ := now() - make_interval(days => GREATEST(retention_days, 1));
    dm BIGINT;
    dh BIGINT;
BEGIN
    DELETE FROM messages WHERE created_at < cutoff;
    GET DIAGNOSTICS dm = ROW_COUNT;
    DELETE FROM message_hashes WHERE last_seen_at < cutoff;
    GET DIAGNOSTICS dh = ROW_COUNT;
    deleted_messages := dm;
    deleted_hashes := dh;
    RETURN NEXT;
END;
$$ LANGUAGE plpgsql;
