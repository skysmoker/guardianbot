-- GuardianBot stage 3 fix: atomic message recording, privacy-preserving metadata, retention policy
-- Migration 005: retention/policy update, purge of member_events, minimal PII

-- 1. Персональные данные: полные URL и media_file_id/упоминания больше не хранятся.
--    Вместо полных ссылок/упоминаний — только хост ссылки (без пути/query/fragment).
ALTER TABLE messages ADD COLUMN IF NOT EXISTS links_hosts TEXT;

-- Безопасная конвертация старых данных (до DROP старых колонок):
-- из старого links_preview извлекаем только хост первой ссылки
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.columns
               WHERE table_name = 'messages' AND column_name = 'links_preview') THEN
        EXECUTE $sql$
            UPDATE messages
            SET links_hosts = NULLIF(
                    lower(split_part(split_part(split_part(links_preview, ',', 1), '://', 2), '/', 1)), '')
            WHERE links_hosts IS NULL AND links_preview IS NOT NULL
        $sql$;
    END IF;
END $$;

ALTER TABLE messages DROP COLUMN IF EXISTS links_preview;
ALTER TABLE messages DROP COLUMN IF EXISTS mentions_preview;
ALTER TABLE messages DROP COLUMN IF EXISTS media_file_id;

-- 1b. Разрешаем статус 'kicked' (исключение участника) в CHECK-ограничении.
--     Статус меняется только событиями Telegram или явными административными действиями.
DO $$
DECLARE
    v_status_constraint TEXT;
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conrelid = 'members'::regclass AND contype = 'c'
                     AND conkey = ARRAY[(SELECT attnum FROM pg_attribute
                                         WHERE attrelid = 'members'::regclass AND attname = 'status')]
                     AND pg_get_constraintdef(oid) LIKE '%kicked%') THEN
        -- находим имя CHECK-ограничения по колонке status (имя может отличаться)
        FOR v_status_constraint IN
            SELECT conname FROM pg_constraint
            WHERE conrelid = 'members'::regclass AND contype = 'c'
              AND conkey = ARRAY[(SELECT attnum FROM pg_attribute
                                  WHERE attrelid = 'members'::regclass AND attname = 'status')]
        LOOP
            EXECUTE format('ALTER TABLE members DROP CONSTRAINT IF EXISTS %I', v_status_constraint);
        END LOOP;
        ALTER TABLE members ADD CONSTRAINT members_status_check
            CHECK (status IN ('active', 'restricted', 'banned', 'kicked', 'left'));
    END IF;
END $$;

-- 2. Атомарная запись сообщения: одна SQL-функция в одной транзакции.
--    Повторная доставка (chat_id, message_id уже существует) не меняет ничего:
--    ни счётчик участника, ни сводку повторов, ни статус.
DROP FUNCTION IF EXISTS record_message(BIGINT, BIGINT, BIGINT, TIMESTAMPTZ, TEXT, BOOLEAN, BOOLEAN, BOOLEAN,
    INTEGER, CHAR(64), INTEGER, INTEGER, TEXT, TEXT, TEXT, TEXT);
CREATE OR REPLACE FUNCTION record_message(
    p_message_id    BIGINT,
    p_chat_id       BIGINT,
    p_user_id       BIGINT,
    p_date          TIMESTAMPTZ,
    p_message_type  TEXT,
    p_has_links     BOOLEAN,
    p_has_mentions  BOOLEAN,
    p_has_forward   BOOLEAN,
    p_text_length   INTEGER,
    p_text_sha256   CHAR(64),
    p_link_count    INTEGER,
    p_mention_count INTEGER,
    p_links_hosts   TEXT,
    p_username      TEXT,
    p_first_name    TEXT,
    p_last_name     TEXT
)
RETURNS TABLE(new_message BOOLEAN, was_duplicate BOOLEAN) AS $$
DECLARE
    v_new_id        BIGINT;
    v_repeat_count  INTEGER;
    v_first_id      BIGINT;
    v_was_duplicate BOOLEAN := FALSE;
BEGIN
    INSERT INTO messages (message_id, chat_id, user_id, date, message_type,
        has_links, has_mentions, has_forward, text_length, text_sha256,
        link_count, mention_count, links_hosts, is_duplicate, duplicate_of)
    VALUES (p_message_id, p_chat_id, p_user_id, p_date, p_message_type,
        p_has_links, p_has_mentions, p_has_forward, p_text_length, p_text_sha256,
        p_link_count, p_mention_count, p_links_hosts, FALSE, NULL)
    ON CONFLICT (chat_id, message_id) DO NOTHING
    RETURNING id INTO v_new_id;

    -- Повторная доставка: ничего не меняем (счётчики/статусы/сводка не трогаются)
    IF v_new_id IS NULL THEN
        RETURN QUERY SELECT FALSE, FALSE;
        RETURN;
    END IF;

    -- Участник обновляется ТОЛЬКО при фактической регистрации нового сообщения.
    -- Статус существующего участника от обычной активности не меняется:
    -- только событиями Telegram (chat_member) или явными административными действиями.
    IF p_user_id IS NOT NULL THEN
        INSERT INTO members (user_id, username, first_name, last_name,
            first_seen_at, last_activity_at, message_count, status)
        VALUES (p_user_id, p_username, p_first_name, p_last_name, now(), now(), 1, 'active')
        ON CONFLICT (user_id) DO UPDATE SET
            username = EXCLUDED.username,
            first_name = EXCLUDED.first_name,
            last_name = EXCLUDED.last_name,
            last_activity_at = now(),
            message_count = members.message_count + 1;
    END IF;

    -- Сводка повторов: "первое сообщение" — с минимальным message_id в этом чате
    -- от пользователя (сообщения могут обрабатываться не строго по порядку).
    IF p_text_sha256 IS NOT NULL AND p_user_id IS NOT NULL THEN
        INSERT INTO message_hashes (chat_id, user_id, text_sha256, repeat_count,
            first_message_id, last_message_id, first_seen_at, last_seen_at)
        VALUES (p_chat_id, p_user_id, p_text_sha256, 1, p_message_id, p_message_id, now(), now())
        ON CONFLICT (chat_id, user_id, text_sha256) DO UPDATE SET
            repeat_count = message_hashes.repeat_count + 1,
            last_message_id = EXCLUDED.last_message_id,
            first_message_id = LEAST(message_hashes.first_message_id, EXCLUDED.first_message_id),
            last_seen_at = now()
        RETURNING repeat_count, first_message_id INTO v_repeat_count, v_first_id;

        IF v_repeat_count > 1 THEN
            v_was_duplicate := TRUE;
            UPDATE messages SET is_duplicate = TRUE,
                duplicate_of = (SELECT id FROM messages WHERE chat_id = p_chat_id AND message_id = v_first_id)
            WHERE id = v_new_id;
        END IF;
    END IF;

    RETURN QUERY SELECT TRUE, v_was_duplicate;
END;
$$ LANGUAGE plpgsql;

-- 3. Политика хранения (согласованные сроки):
--    - messages (метаданные сообщений): 30 дней по created_at;
--    - message_hashes (сводка повторов): 30 дней с последнего появления (last_seen_at);
--    - member_events (вход/выход/статусы): 90 дней по created_at;
--    - members — бессрочно (актуальные сведения об участниках), автоматически не очищается.
--    Все удаления выполняются одной транзакцией функции.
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
RETURNS TABLE(deleted_messages BIGINT, deleted_hashes BIGINT, deleted_member_events BIGINT) AS $$
DECLARE
    v_msg_days   INTEGER := GREATEST($1, 1);
    v_event_days INTEGER := GREATEST($2, 1);
    v_msg_cutoff TIMESTAMPTZ := now() - make_interval(days => v_msg_days);
    v_ev_cutoff  TIMESTAMPTZ := now() - make_interval(days => v_event_days);
    dm BIGINT := 0;
    dh BIGINT := 0;
    de BIGINT := 0;
BEGIN
    DELETE FROM messages WHERE created_at < v_msg_cutoff;
    GET DIAGNOSTICS dm = ROW_COUNT;
    DELETE FROM message_hashes WHERE last_seen_at < v_msg_cutoff;
    GET DIAGNOSTICS dh = ROW_COUNT;
    DELETE FROM member_events WHERE created_at < v_ev_cutoff;
    GET DIAGNOSTICS de = ROW_COUNT;
    deleted_messages := dm;
    deleted_hashes := dh;
    deleted_member_events := de;
    RETURN NEXT;
END;
$$ LANGUAGE plpgsql;

-- 4. Индекс для очистки member_events по created_at
CREATE INDEX IF NOT EXISTS idx_member_events_created_at ON member_events (created_at);

-- 5. Права прикладной роли (миграция выполняется от guardianbot; на случай
--    применения суперпользователем — выдаём права роли guardianbot).
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'guardianbot') THEN
        EXECUTE 'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO guardianbot';
        EXECUTE 'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO guardianbot';
        EXECUTE 'GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO guardianbot';
    END IF;
END $$;

