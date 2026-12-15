-- GuardianBot stage 4: moderation engine (shadow mode only, no automatic actions)
-- Migration 006: moderation_results, moderation_rule_overrides, purge_old_data() v3

-- 1. Результаты анализа сообщений движком модерации (только наблюдение).
--    Никаких санкций/удалений: таблица только фиксирует вердикт по каждому новому сообщению.
--    Текст сообщения не хранится: только балл, признаки, объяснение и списки.
CREATE TABLE IF NOT EXISTS moderation_results (
    id                 BIGSERIAL PRIMARY KEY,
    chat_id            BIGINT NOT NULL,
    message_id         BIGINT NOT NULL,
    user_id            BIGINT,
    message_db_id      BIGINT,
    risk_score         INTEGER NOT NULL DEFAULT 0,
    risk_level         TEXT NOT NULL DEFAULT 'low'
        CHECK (risk_level IN ('low', 'medium', 'high')),
    matched_rules      TEXT[] NOT NULL DEFAULT '{}',
    signals            JSONB NOT NULL DEFAULT '{}'::jsonb,
    explanation        TEXT NOT NULL DEFAULT '',
    action             TEXT NOT NULL DEFAULT 'none' CHECK (action = 'none'),
    mode               TEXT NOT NULL DEFAULT 'shadow' CHECK (mode = 'shadow'),
    signal_sha256      CHAR(64),
    analyzed_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (chat_id, message_id)
);

CREATE INDEX IF NOT EXISTS idx_moderation_results_analyzed_at ON moderation_results (analyzed_at DESC);
CREATE INDEX IF NOT EXISTS idx_moderation_results_risk_level ON moderation_results (risk_level, analyzed_at DESC);
CREATE INDEX IF NOT EXISTS idx_moderation_results_user_date ON moderation_results (user_id, analyzed_at DESC);
CREATE INDEX IF NOT EXISTS idx_moderation_results_chat_date ON moderation_results (chat_id, analyzed_at DESC);
CREATE INDEX IF NOT EXISTS idx_moderation_results_medium_high
    ON moderation_results (analyzed_at DESC) WHERE risk_level IN ('medium', 'high');

-- 2. Отключение отдельных правил без изменения исходного кода (применяется без перезапуска).
--    enabled = FALSE -> правило отключено.
CREATE TABLE IF NOT EXISTS moderation_rule_overrides (
    rule_id      TEXT PRIMARY KEY,
    enabled      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 3. Очистка устаревших результатов модерации (срок — как у метаданных сообщений).
CREATE OR REPLACE FUNCTION purge_moderation_data(retention_days INTEGER DEFAULT 30)
RETURNS BIGINT AS $$
DECLARE
    v_cutoff TIMESTAMPTZ := now() - make_interval(days => GREATEST($1, 1));
    dr BIGINT := 0;
BEGIN
    DELETE FROM moderation_results WHERE analyzed_at < v_cutoff;
    GET DIAGNOSTICS dr = ROW_COUNT;
    RETURN dr;
END;
$$ LANGUAGE plpgsql;

-- 4. Расширенная purge_old_data: удаляет также устаревшие moderation_results.
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT p.oid::regprocedure AS sig
             FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
             WHERE n.nspname = 'public' AND p.proname = 'purge_old_data' LOOP
        EXECUTE 'DROP FUNCTION ' || r.sig;
    END LOOP;
END $$;

CREATE OR REPLACE FUNCTION purge_old_data(msg_retention_days INTEGER DEFAULT 30, event_retention_days INTEGER DEFAULT 90)
RETURNS TABLE(deleted_messages BIGINT, deleted_hashes BIGINT, deleted_member_events BIGINT, deleted_moderation_results BIGINT) AS $$
DECLARE
    v_msg_days   INTEGER := GREATEST($1, 1);
    v_event_days INTEGER := GREATEST($2, 1);
    v_msg_cutoff TIMESTAMPTZ := now() - make_interval(days => v_msg_days);
    v_ev_cutoff  TIMESTAMPTZ := now() - make_interval(days => v_event_days);
    dm BIGINT := 0;
    dh BIGINT := 0;
    de BIGINT := 0;
    dmr BIGINT := 0;
BEGIN
    DELETE FROM messages WHERE created_at < v_msg_cutoff;
    GET DIAGNOSTICS dm = ROW_COUNT;
    DELETE FROM message_hashes WHERE last_seen_at < v_msg_cutoff;
    GET DIAGNOSTICS dh = ROW_COUNT;
    DELETE FROM member_events WHERE created_at < v_ev_cutoff;
    GET DIAGNOSTICS de = ROW_COUNT;
    DELETE FROM moderation_results WHERE analyzed_at < v_msg_cutoff;
    GET DIAGNOSTICS dmr = ROW_COUNT;
    deleted_messages := dm;
    deleted_hashes := dh;
    deleted_member_events := de;
    deleted_moderation_results := dmr;
    RETURN NEXT;
END;
$$ LANGUAGE plpgsql;

-- 5. Права прикладной роли (миграция обычно выполняется от guardianbot; на случай админа).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'guardianbot') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO guardianbot';
        EXECUTE 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO guardianbot';
        EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO guardianbot';
    END IF;
END $$;
