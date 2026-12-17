-- GuardianBot D1: миграция 007 — CHECK moderation_results.action / mode (Вариант 1, решение владельца).
--
-- Статус: ПОДГОТОВЛЕНА, на production НЕ применялась. Лежит в отдельном каталоге
-- docker/postgres-init/migrations_pending_007/ и НЕ входит в migrations/ (001–006), поэтому
-- apply_migrations/integration_runner/Release Check (ровно 6 миграций) её не видят.
-- Применяется ТОЛЬКО владельцем отдельной командой после read-only проверки данных:
--   * тестовая БД gb_test (после 001–006) — ожидаемый no-op (CHECK уже созданы 006);
--   * production — после scripts/check_moderation_results_007.sql и отдельного разрешения.
-- Подробности и команды: docs/d1_schema_check_decision.md
--
-- Контракт (как в 006): action = 'none' и mode = 'shadow'. Никакие delete/restrict/ban/enforced
-- не разрешаются. Идемпотентность: добавляет CHECK только если констрейнта с таким именем нет.
-- Безопасность: атомарно (одна транзакция psql); при наличии «плохих» строк — отказ
-- (RAISE EXCEPTION) без изменений. Команда применения: psql -X -v ON_ERROR_STOP=1 --single-transaction.

BEGIN;

DO $$
DECLARE
    v_bad       BIGINT := 0;
    v_sample    TEXT;
    v_existing  INTEGER := 0;
BEGIN
    -- 1. Таблица должна существовать (миграция 006 уже применена).
    IF NOT EXISTS (
        SELECT 1 FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = 'moderation_results' AND c.relkind IN ('r', 'p')
    ) THEN
        RAISE EXCEPTION '007 refused: table moderation_results not found (apply 001-006 first)';
    END IF;

    -- 2. Предварительная проверка существующих данных: любая строка, где action/mode не равно
    --    'none'/'shadow' (включая NULL), делает добавление CHECK невозможным без разбора.
    SELECT count(*) INTO v_bad
    FROM public.moderation_results
    WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow';

    IF v_bad > 0 THEN
        SELECT format('action=%s, mode=%s, count=%s', action, mode, count(*))
        INTO v_sample
        FROM public.moderation_results
        WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow'
        GROUP BY action, mode
        ORDER BY count(*) DESC
        LIMIT 1;
        RAISE EXCEPTION '007 refused: % row(s) with action<>none or mode<>shadow (e.g. %) — resolve data first; schema not changed', v_bad, v_sample;
    END IF;

    -- 3. CHECK action = 'none' (имя констрейнта как у 006).
    SELECT count(*) INTO v_existing FROM pg_constraint
    WHERE conrelid = 'public.moderation_results'::regclass
      AND conname = 'moderation_results_action_check';
    IF v_existing = 0 THEN
        ALTER TABLE public.moderation_results
            ADD CONSTRAINT moderation_results_action_check CHECK (action = 'none');
        RAISE NOTICE '007: added moderation_results_action_check';
    ELSE
        RAISE NOTICE '007: moderation_results_action_check already exists, skipping';
    END IF;

    -- 4. CHECK mode = 'shadow' (имя констрейнта как у 006).
    SELECT count(*) INTO v_existing FROM pg_constraint
    WHERE conrelid = 'public.moderation_results'::regclass
      AND conname = 'moderation_results_mode_check';
    IF v_existing = 0 THEN
        ALTER TABLE public.moderation_results
            ADD CONSTRAINT moderation_results_mode_check CHECK (mode = 'shadow');
        RAISE NOTICE '007: added moderation_results_mode_check';
    ELSE
        RAISE NOTICE '007: moderation_results_mode_check already exists, skipping';
    END IF;

    RAISE NOTICE '007: done (action/mode CHECK present; shadow-only contract kept)';
END
$$;

COMMIT;
