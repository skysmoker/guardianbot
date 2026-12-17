# D1 — решение по CHECK-ограничениям `moderation_results.action` / `mode` (006 vs production)

Статус: **требуется решение владельца; документ только описывает варианты, миграция НЕ готовится,
`006_moderation_shadow.sql` НЕ изменялся, на production-DB ничего не запускалось.**
Ветка: `fast-track-package`. Правила/веса/пороги/RULES_VERSION не затрагиваются.

## 1. Факты (проверено чтением файлов, без подключения к production-DB)

Миграции репозитория `docker/postgres-init/migrations/` (6 файлов, применяются по порядку, идемпотентно):
`001_members_messages.sql`, `002_retention_indexes.sql`, `003_moderation_metadata.sql`,
`004_member_events.sql`, `005_atomic_accounting.sql`, `006_moderation_shadow.sql`.

`006_moderation_shadow.sql` создаёт `moderation_results` и `moderation_actions` и добавляет CHECK-контракты:
* `moderation_results_action_check`: `CHECK (action = 'none')` — в shadow-режиме движок только фиксирует
  вердикт, никаких санкций; любое другое значение `action` (delete/restrict/ban/...) отвергается БД;
* `moderation_results_mode_check`: `CHECK (mode = 'shadow')` — режим только `shadow`.

Production-БД (схема, созданная ранее до 006): таблица `moderation_results` **не имеет** этих CHECK —
`action`/`mode` фактически ничем не ограничены на уровне БД. Т.е. на production схема «слабее» 006:
код, который пишет `action='none', mode='shadow'`, работает, но БД не защитит от записи другого значения
(например, при будущем включении санкций или ошибке кода). Это расхождение схемы (schema drift) и есть D1.

Следствия расхождения:
1. Код приложения в shadow-режиме пишет только `action='none'`/`mode='shadow'`, поэтому функционально
   production сейчас работает; расхождение — про гарантии целостности данных, а не про текущий сбой.
2. Любая будущая миграция production, приводящая схему к 006, должна сначала убедиться, что в
   `moderation_results` нет строк с `action <> 'none'` или `mode <> 'shadow'` — иначе `ALTER TABLE ...
   ADD CONSTRAINT ... CHECK` упадёт (или потребует `NOT VALID`).
3. Тестовая БД `gb_test` после применения 001–006 имеет CHECK, и интеграционные тесты проверяют
   контракт (`test_check_constraints`, `test_check_constraints_reject_invalid_values`,
   `test_moderation_constraints_and_check_failure_isolation`): `action='ban'`/`mode='active'` →
   `CheckViolationError`; допустимая пара только `('none','shadow')`.
4. Release Check v3 помечает `d1_schema_drift` как DEFERRABLE `fail`/`not_verified`, пока расхождение
   не устранено решением владельца; это НЕ блокирует RC автоматически, но требует явного решения.

## 2. Варианты решения

### Вариант 1 (рекомендуемый): сохранить CHECK-контракт 006 и привести production к нему отдельной
согласованной миграцией **после** проверки данных.
* Подготовка (read-only запросы, выполняет владелец/администратор на production):
  ```sql
  SELECT action, mode, count(*) FROM moderation_results GROUP BY 1, 2;
  SELECT count(*) FROM moderation_results WHERE action IS DISTINCT FROM 'none' OR mode IS DISTINCT FROM 'shadow';
  ```
  Ожидается только `('none','shadow')` и 0 «плохих» строк.
* Затем (отдельное разрешение владельца, НЕ в этом пакете) миграция `007_...sql`:
  `ALTER TABLE moderation_results ADD CONSTRAINT moderation_results_action_check CHECK (action = 'none');`
  `ALTER TABLE moderation_results ADD CONSTRAINT moderation_results_mode_check CHECK (mode = 'shadow');`
  (идемпотентно: `IF NOT EXISTS`-подобная проверка через `pg_constraint` или `DO $$ ... $$`).
* Плюсы: БД гарантирует shadow-only и отсутствие случайных санкций; тестовая и production-схемы совпадают.
* Минусы: при будущем включении санкций CHECK придётся снимать/менять новой миграцией (что и так
  потребует согласования и RULES_VERSION-процесса).

### Вариант 2: ослабить 006 под production (убрать CHECK или расширить допустимые значения).
* Потребует изменения `006_moderation_shadow.sql` (запрещено в этом пакете) или новой миграции
  `ALTER TABLE ... DROP CONSTRAINT ...` на обеих БД.
* Плюсы: меньше шагов на production сейчас.
* Минусы: теряется защита «shadow-only» на уровне БД; тестовая схема перестаёт соответствовать
  исходному контракту 006; любые тесты, ожидающие CHECK, придётся менять; расширение значений
  (`delete/restrict/ban`) фактически открывает путь к санкциям без отдельного решения владельца.
  **Не рекомендуется.**

### Вариант 3: оставить как есть (production без CHECK, 006 с CHECK), зафиксировать как осознанный
компромисс до включения санкций.
* Ничего не делать; в Release Check `d1_schema_drift` остаётся `fail`/`not_verified` (DEFERRABLE).
* Плюсы: ноль изменений на production.
* Минусы: постоянный шум в отчёте готовности; дрейф схемы сохраняется; при первом же реальном
  включении санкций или ручной правке БД ограничения не защитят.

### Вариант 4: `NOT VALID` CHECK на production (быстрый шаг без блокировки таблицы).
* `ALTER TABLE ... ADD CONSTRAINT ... CHECK (...) NOT VALID;` — новые строки проверяются, старые нет;
  затем `VALIDATE CONSTRAINT` после проверки данных. По сути подшаг варианта 1; отдельно не нужен,
  если таблица небольшая (в тестовой БД — доли секунды).

## 3. Рекомендация

**Вариант 1**: сохранить контракт 006 (`action='none'`, `mode='shadow'`), сначала выполнить
read-only проверку данных на production, затем — отдельным решением владельца — миграция 007 с
добавлением CHECK (идемпотентно, с предварительной проверкой отсутствия «плохих» строк).
До решения владельца: `006_moderation_shadow.sql` не менять, production-миграцию не готовить и не
применять, `d1_schema_drift` в Release Check остаётся `fail` (DEFERRABLE) с явной ссылкой на этот документ.

## 4. Что НЕ делалось в этом пакете

* `006_moderation_shadow.sql` не изменялся;
* production-DB не подключалась (ни read-only, ни запись), миграции на production не запускались;
* миграция 007 не создавалась (только описание варианта и запросов проверки);
* RULES_VERSION, правила, веса, пороги не менялись.

## 5. Проверка после решения (когда владелец одобрит)

1. На production (read-only): `SELECT action, mode, count(*) ... GROUP BY 1,2` → только `none/shadow`.
2. Миграция 007 применена; `pg_constraint` содержит оба CHECK; повторное применение — no-op.
3. На тестовой БД `gb_test`: миграции 001–007 применяются идемпотентно; интеграционные тесты
   `test_check_constraints*` проходят (включая `ban`/`active` → CheckViolation).
4. Release Check: `d1_schema_drift` → `ok`, `migrations` → `ok` (при реальном прогоне на test-DB).
