# D1 — решение по CHECK-ограничениям `moderation_results.action` / `mode` (006 vs production)

Статус: **решение владельца принято: Вариант 1 — сохранить CHECK 006 и добавить их на production
миграцией 007 после read-only проверки данных** (дополнение владельца к пакету 3, 2026-12-17).
Миграция 007 подготовлена отдельно (`docker/postgres-init/migrations_pending_007/007_moderation_results_checks.sql`),
на production НЕ применялась и НЕ проверялась на production-DB (агент к production-DB не подключался,
read-only SQL-проверку выполняет владелец). `006_moderation_shadow.sql` НЕ изменялся.
Ветка: `fast-track-package`. Правила/веса/пороги/RULES_VERSION не затрагиваются.

## 1. Технический вывод (D1)

1. **Что расходится.** `006_moderation_shadow.sql` создаёт таблицу `moderation_results` с двумя
   inline-CHECK-контрактами (PostgreSQL даёт им имена автоматически):
   * `moderation_results_action_check`: `CHECK (action = 'none')` — в shadow-режиме движок только
     фиксирует вердикт; любое другое значение `action` (`delete`/`restrict`/`ban`/…) отвергается БД;
   * `moderation_results_mode_check`: `CHECK (mode = 'shadow')` — режим только `shadow`.
   Production-БД (схема создана до 006): таблица `moderation_results` этих CHECK **не имеет** —
   `action`/`mode` фактически ничем не ограничены на уровне БД. Код приложения в shadow-режиме пишет
   только `('none','shadow')`, поэтому функционально production работает; расхождение — про гарантии
   целостности (БД не защитит от случайной записи другого значения при ошибке кода или ручной правке).
2. **Нужны ли CHECK.** Да. CHECK — единственная гарантия на уровне БД, что shadow-режим не превратится
   в санкции «по ошибке» (запись `action='delete'`/`'ban'` или `mode='active'` невозможна без явного
   изменения схемы и отдельного решения владельца). Ослаблять 006 (вариант 2) нельзя: это откроет путь
   к санкциям без решения и сломает тестовый контракт `test_check_constraints*`. Оставлять как есть
   (вариант 3) — постоянный дрейф схемы и шум в Release Check.
3. **Что проверить на production ДО добавления CHECK (read-only).** Наличие «плохих» строк:
   `action <> 'none'` или `mode <> 'shadow'` (NULL тоже «плохое»: `IS DISTINCT FROM`). Если таких строк
   0 — `ADD CONSTRAINT ... CHECK` пройдёт сразу (обычный `CHECK` валидирует существующие строки).
   Если строки есть — `ALTER TABLE ... ADD CONSTRAINT` упадёт с ошибкой `check constraint ... is violated
   by some row`; в этом случае НЕ применять 007 до разбора строк (владелец решает, что с ними делать;
   альтернатива — `NOT VALID` + разбор + `VALIDATE CONSTRAINT`, см. раздел 5).
4. **Почему отдельной миграцией 007, а не правкой 006.** 001–006 уже применены на production и на
   тестовой БД (в `schema_migrations`); менять 006 запрещено (и это сломало бы контрольные суммы
   применённых миграций). 007 идемпотентна: добавляет CHECK только если констрейнта с таким именем ещё
   нет (повторный запуск — no-op); перед добавлением проверяет отсутствие «плохих» строк и при их
   наличии завершается понятной ошибкой, ничего не изменив.
5. **Где лежит 007 и почему не в `migrations/`.** `scripts/integration_runner.py` (`run_migrations`) и
   Release Check ожидают в `docker/postgres-init/migrations/` ровно 6 файлов 001–006 и ровно 6 строк в
   `schema_migrations`. Поэтому 007 лежит в отдельном каталоге
   `docker/postgres-init/migrations_pending_007/` и применяется ТОЛЬКО отдельной командой владельца
   (после 001–006), сначала на тестовой БД `gb_test`, затем — после read-only проверки и отдельного
   разрешения — на production. Автоматический `apply_migrations` её не видит.
6. **Как не допустить случайного включения enforced-режима.** Ни 007, ни код не расширяют допустимые
   значения: CHECK остаются `action='none'` и `mode='shadow'`. Записи `delete`/`restrict`/`ban`/
   `enforced` не появляются ни в коде, ни в миграции. Для будущих санкций потребуется отдельная
   миграция (снять/изменить CHECK) + решение владельца + RULES_VERSION-процесс — CHECK это тормозит.

## 2. Факты (проверено чтением файлов, без подключения к production-DB)

Миграции репозитория `docker/postgres-init/migrations/` (6 файлов, применяются по порядку, идемпотентно):
`001_members_messages.sql`, `002_retention_indexes.sql`, `003_moderation_metadata.sql`,
`004_member_events.sql`, `005_atomic_accounting.sql`, `006_moderation_shadow.sql`.

Тестовая БД `gb_test` после применения 001–006 имеет CHECK; интеграционные тесты проверяют контракт
(`test_check_constraints`, `test_check_constraints_reject_invalid_values`,
`test_moderation_constraints_and_check_failure_isolation`): `action='ban'`/`mode='active'` →
`CheckViolationError`; допустимая пара только `('none','shadow')`.

## 3. Read-only проверка production (выполняет ТОЛЬКО владелец/администратор)

Файл: `scripts/check_moderation_results_007.sql` (только `SELECT`, ничего не меняет). Запуск, например:
`sudo docker exec -i guardianbot-postgres psql -X -U guardianbot -d guardianbot -v ON_ERROR_STOP=1 --single-transaction < scripts/check_moderation_results_007.sql`
(имя контейнера/роли/БД — по фактическому `docker-compose.yml` production; агент production-DB не касается).

Ожидаемый результат для безопасного применения 007:
* `SELECT action, mode, count(*) FROM moderation_results GROUP BY 1, 2;` → только строка `none | shadow`;
* `bad_rows = 0` (`WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow'`);
* `existing_checks = 0` (констрейнтов с именами `moderation_results_action_check`/`_mode_check` ещё нет;
  если уже есть — 007 ничего не сделает, это no-op);
* `table_exists = true`; `rows_total` — для справки.

## 4. Миграция 007 (подготовлена; на production НЕ применялась)

Файл: `docker/postgres-init/migrations_pending_007/007_moderation_results_checks.sql`.

Что делает (в одной транзакции `BEGIN … COMMIT`, идемпотентно):
1. Проверяет, что таблица `moderation_results` существует (иначе — понятная ошибка).
2. Считает «плохие» строки; если > 0 — `RAISE EXCEPTION` с количеством и примером, транзакция
   откатывается, схема не меняется.
3. Если констрейнта `moderation_results_action_check` нет — `ALTER TABLE moderation_results
   ADD CONSTRAINT moderation_results_action_check CHECK (action = 'none')`; если есть — NOTICE и пропуск.
4. То же для `moderation_results_mode_check` (`CHECK (mode = 'shadow')`).
5. `NOTICE` об итоге. Повторный запуск: оба констрейнта уже есть → только NOTICE, изменений нет.

Порядок применения (решение владельца, НЕ в этом пакете для production):
* **Тестовая БД `gb_test`** (после 001–006, контейнер поднят владельцем; на `gb_test` констрейнты уже
  есть от 006 → 007 должна пройти как no-op с NOTICE «already exists», это и есть проверка
  идемпотентности на реальной БД). Файл копируется в контейнер через stdin (bind-mount `/opt` в
  контейнере нет):
  ```
  sudo docker exec -i guardianbot-test-postgres psql -X -U gb_test_admin -d gb_test -v ON_ERROR_STOP=1 --single-transaction < /opt/guardianbot-testing/docker/postgres-init/migrations_pending_007/007_moderation_results_checks.sql
  # повтор:
  sudo docker exec -i guardianbot-test-postgres psql -X -U gb_test_admin -d gb_test -v ON_ERROR_STOP=1 --single-transaction < /opt/guardianbot-testing/docker/postgres-init/migrations_pending_007/007_moderation_results_checks.sql
  # проверка констрейнтов:
  sudo docker exec -i guardianbot-test-postgres psql -X -U gb_test_admin -d gb_test -c "SELECT conname, pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid='moderation_results'::regclass AND conname LIKE 'moderation_results_%_check' ORDER BY 1"
  ```
  Затем — повторный прогон интеграционных тестов (`run_db_integration.sh`).
* **Production** (после read-only проверки раздела 3 и отдельного разрешения владельца; роль — владелец
  таблицы или суперпользователь):
  ```
  sudo docker exec -i guardianbot-postgres psql -X -U guardianbot -d guardianbot -v ON_ERROR_STOP=1 --single-transaction < /opt/guardianbot-repo/docker/postgres-init/migrations_pending_007/007_moderation_results_checks.sql
  ```
  (путь к файлу — там, где владелец положил его из репозитория; ничего не коммитится в `/opt/guardianbot`).
  После применения — тот же `SELECT ... FROM pg_constraint ...`. При повторном запуске — no-op.

## 5. Ошибки и безопасное применение

| Ситуация | Что произойдёт | Что делать |
|---|---|---|
| В `moderation_results` есть строки с `action <> 'none'`/`mode <> 'shadow'` (или NULL) | `RAISE EXCEPTION`: `007 refused: N row(s) ...`; транзакция откатана, схема не изменена | НЕ применять 007; выяснить происхождение строк (владелец). Только после разбора: либо привести строки к `('none','shadow')` отдельным согласованным действием, либо применить CHECK как `NOT VALID` (проверяет новые строки), разобрать старые и затем `VALIDATE CONSTRAINT` |
| Констрейнты уже есть (повторный запуск; `gb_test` после 006) | NOTICE `already exists, skipping`; изменений нет | ничего — это ожидаемый no-op |
| Таблицы `moderation_results` нет (не применена 006) | `RAISE EXCEPTION`: `007 refused: table moderation_results not found` | сначала применить 001–006, затем 007 |
| Нет прав на `ALTER TABLE` (роль не владелец и не суперпользователь) | `ERROR: must be owner of table moderation_results` | выполнять от владельца таблицы/админа (`guardianbot` / `gb_test_admin`) |
| Таблица большая, блокировка на `ADD CONSTRAINT` нежелательна | `ALTER TABLE` берёт `ACCESS EXCLUSIVE` на короткое время (сканирование таблицы) | для малого объёма (текущий shadow-пилот) допустимо; при больших таблицах — `NOT VALID` + `VALIDATE CONSTRAINT` (менее строгая блокировка) |
| Миграция прервана | транзакция откатывается целиком | повторить запуск; частичных изменений не остаётся |

Откат 007 (только отдельным решением владельца, если понадобится):
`ALTER TABLE moderation_results DROP CONSTRAINT IF EXISTS moderation_results_action_check, DROP CONSTRAINT IF EXISTS moderation_results_mode_check;`
— не выполнять без согласования: снятие CHECK возвращает дрейф схемы.

## 6. Что сделано в этом пакете и что НЕ делалось

Сделано:
* зафиксировано решение владельца (Вариант 1);
* подготовлена идемпотентная миграция 007 в отдельном каталоге `migrations_pending_007/`
  (в `migrations/` по-прежнему 6 файлов 001–006; `006_moderation_shadow.sql` не изменялся);
* подготовлен read-only SQL для проверки production (`scripts/check_moderation_results_007.sql`);
* обновлён этот документ (технический вывод, ошибки, безопасное применение).

НЕ делалось:
* production-DB не подключалась (ни read-only, ни запись), read-only проверка не выполнялась — только
  подготовлен SQL для владельца; миграция 007 на production не применялась;
* 007 не проверялась на реальной PostgreSQL (ни на production, ни на `gb_test`) — агент не имеет
  прав docker/sudo и не поднимал контейнер; SQL проверен статически (структура/баланс DO-блоков) и
  выполняется владельцем по команде из раздела 4;
* правила, веса, пороги, RULES_VERSION не менялись; записи `delete`/`restrict`/`ban`/`enforced` не
  добавлялись.

## 7. Проверка после решения (когда владелец одобрит и выполнит)

1. На production (read-only): `check_moderation_results_007.sql` → только `none/shadow`, `bad_rows = 0`.
2. Миграция 007 применена (тестовая БД — no-op; production — добавлены оба CHECK); повторное
   применение — no-op.
3. На тестовой БД `gb_test`: миграции 001–006 применяются идемпотентно; интеграционные тесты
   `test_check_constraints*` проходят (включая `ban`/`active` → CheckViolation).
4. Release Check: `d1_schema_drift` → `ok` (решение владельца зафиксировано, CHECK в 006); `migrations` → `ok`
   (при реальном прогоне на test-DB с 6 применёнными миграциями).
   Примечание: если после 007 на `gb_test` в `schema_migrations` добавить строку `007`, отчёт Release Check
   по-прежнему ожидает ровно 6 строк (001–006) и пометит `migrations`/`pg_integration` как не ok — до
   отдельного согласования обновления проверки; 007 на `gb_test` — no-op и в `schema_migrations` не пишется
   (применяется вручную через psql, не через `apply_migrations`).
