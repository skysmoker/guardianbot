-- GuardianBot D1: READ-ONLY проверка данных moderation_results перед миграцией 007.
--
-- Выполняет ТОЛЬКО владелец/администратор на production (агент к production-DB не подключается).
-- Ничего не изменяет: только SELECT. Запуск, например:
--   sudo docker exec -i guardianbot-postgres psql -U guardianbot -d guardianbot -v ON_ERROR_STOP=1 -f - < check_moderation_results_007.sql
-- (имена контейнера/роли/БД — по фактическому docker-compose.yml production).
--
-- Ожидаемый результат для безопасного применения 007:
--   * action_mode_groups: только строка action='none', mode='shadow';
--   * bad_rows = 0;
--   * existing_checks = 0 (если 2 — CHECK уже есть, 007 будет no-op).

\echo '== 1. Распределение action/mode (ожидается только none | shadow) =='
SELECT action, mode, count(*) AS rows
FROM public.moderation_results
GROUP BY 1, 2
ORDER BY 3 DESC;

\echo '== 2. Плохие строки: action<>none или mode<>shadow или NULL (ожидается 0) =='
SELECT count(*) AS bad_rows
FROM public.moderation_results
WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow';

\echo '== 3. Примеры плохих строк (ожидается 0 строк) =='
SELECT action, mode, count(*) AS rows
FROM public.moderation_results
WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow'
GROUP BY 1, 2
ORDER BY 3 DESC
LIMIT 5;

\echo '== 4. Существующие CHECK-констрейнты action/mode (ожидается 0; 2 = уже есть) =='
SELECT conname, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid = 'public.moderation_results'::regclass
  AND conname IN ('moderation_results_action_check', 'moderation_results_mode_check')
ORDER BY conname;

\echo '== 5. Справка: таблица, всего строк, размер =='
SELECT to_regclass('public.moderation_results') AS table_name,
       (SELECT count(*) FROM public.moderation_results) AS rows_total,
       pg_size_pretty(pg_total_relation_size('public.moderation_results')) AS total_size;

\echo '== 6. Справка: применённые миграции =='
SELECT version, applied_at FROM public.schema_migrations ORDER BY 1;
