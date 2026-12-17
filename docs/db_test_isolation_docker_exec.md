# GuardianBot 3.0 — запуск интеграционных тестов PostgreSQL в варианте Б (docker exec)

Статус: **подготовлено к запуску, НЕ запускалось на реальной PostgreSQL** (контейнер
`guardianbot-test-postgres` не создавался; запуск только после отдельного разрешения владельца).
Документ описывает два взаимозаменяемых режима подключения к тестовой БД `gb_test`.

## 1. Два режима

| | Вариант А — loopback | Вариант Б — docker exec |
|---|---|---|
| Как опубликован порт | `127.0.0.1:55432 -> 5432` в `docker-compose.test.yml` | порт НЕ публикуется (`ports` закомментировать) |
| Хост/порт в DSN | `127.0.0.1:55432` (или `localhost`/`::1`) | `guardianbot-test-postgres:5432` |
| Где исполняется код тестов | процесс на VPS вне контейнера | процесс **внутри** контейнера `guardianbot-test-postgres` |
| Проверка `GB_TEST_PG_MODE` | `loopback` (по умолчанию) | `docker-exec` (или `--exec-mode` у `integration_runner.py`) |
| `inet_server_port()` в identity-проверке | может быть `55432` → `check_server_port=False` | `5432` → `check_server_port=True` |
| Runtime-guard сети (integration runner) | только `127.0.0.1/localhost/::1:55432` | только `guardianbot-test-postgres:5432` |

Сеть контейнера остаётся `internal: true` (172.31.20.0/24) в обоих вариантах: вариант Б лишь
убирает публикацию порта, а не ослабляет изоляцию. Python-код стенда с зависимостями
(`asyncpg` и др.) должен быть доступен внутри контейнера (например, смонтировать
`/opt/guardianbot-testing` read-only в compose); секреты тестовой БД в образ не копируются.

## 2. Что изменено в скриптах (только staging → VPS `/opt/guardianbot-testing/scripts/`)

`scripts/integration_runner.py`:
* `_allowed_endpoints()` — в `GB_TEST_PG_MODE=docker-exec` runtime-guard и audit-hook
  разрешают ровно `guardianbot-test-postgres:5432`; в loopback (по умолчанию) — прежние
  `127.0.0.1/localhost/::1:55432`;
* `--exec-mode` — явный флаг варианта Б (устанавливает `GB_TEST_PG_MODE=docker-exec` до
  разбора DSN и установки guard);
* `run_migrations(..., mode=...)` — `verify_connection_identity(..., check_server_port=(mode == "docker-exec"))`;
  в отчёт миграций и сводку пишется `mode`/`dsn_mode`;
* `isolation` вызывается с `mode=dsn_mode`; подсказка `executor_install_hint()`.

`scripts/check_db_isolation.py`:
* `db_checks(..., mode=...)` — `check_server_port=(mode == "docker-exec")` для app/admin identity;
  в loopback в `db.checks.connection_mode` фиксируется `mode`, `dsn_port=55432`,
  `server_port_check=false` (порт уже проверен `db_guard`);
* `run_checks(..., mode=...)` и `main()` пробрасывают `GB_TEST_PG_MODE` в отчёт (`"mode"`).

`tests/integration/test_db_integration.py` (исправленные дефекты, см. `docs/d1_schema_check_decision.md` и отчёт):
* `_dsn_mode()` / `_verify()` — тот же принцип: `check_server_port` только в `docker-exec`;
* `load_rule_overrides` ожидается корректно (`await`), CHECK-контракты 006 проверяются как
  присутствующие, тест атомарности `record_message` использует явную транзакцию с rollback,
  дублирующий `INSERT` удалён, добавлены `ban`/`active` CheckViolation-кейсы.

`.pg-test.env.example` дополняется DSN для docker-exec (переменные `GB_TEST_PG_EXEC_DSN`,
`GB_TEST_PG_EXEC_ADMIN_DSN` — образец с `change-me`). В реальный `.pg-test.env` (chmod 600,
не в git) владелец/администратор добавляет те же две строки со своими тестовыми
паролями — сам файл скриптами не переписывается.

## 3. Как запустить (после разрешения владельца)

Вариант А (без изменений):
```
sudo docker compose -p guardianbot-testing -f /opt/guardianbot-testing/docker-compose.test.yml \
     --env-file /opt/guardianbot-testing/.pg-test.env up -d
sudo GB_TEST_DOCKER_PREFIX=sudo bash /opt/guardianbot-testing/scripts/run_db_integration.sh
```

Вариант Б (docker exec):
1. В `docker-compose.test.yml`: закомментировать блок `ports:` (порт не публикуется) и, если код
   стенда не в образе, смонтировать `/opt/guardianbot-testing` в контейнер, например:
   `- /opt/guardianbot-testing:/opt/guardianbot-testing:ro` (read-only — достаточно для тестов;
   запись отчётов идёт на хост через отдельный каталог или через `docker cp`).
2. `docker compose ... up -d` (сеть остаётся `internal: true`).
3. Запуск внутри контейнера (нужен python3 + asyncpg; в образе postgres:17.6 их нет —
   поэтому используйте отдельный образ/оверлей или `docker exec` из venv-контейнера,
   подключённого к `guardianbot-test-network`; DSN — `GB_TEST_PG_EXEC_DSN`/`GB_TEST_PG_EXEC_ADMIN_DSN`):
```
docker exec -i guardianbot-test-postgres bash -lc \
  'export GB_TEST_PG_MODE=docker-exec GB_TEST_PG_DSN="$GB_TEST_PG_EXEC_DSN" \
          GB_TEST_PG_ADMIN_DSN="$GB_TEST_PG_EXEC_ADMIN_DSN"; \
   python3 scripts/integration_runner.py --mode all --exec-mode'
```
4. Проверка изоляции (read-only): `python3 scripts/check_db_isolation.py --dsn-only` с
   `GB_TEST_PG_MODE=docker-exec` (docker-часть изнутри контейнера не нужна).

## 4. Коды выхода и честность

Коды `integration_runner.py`: `0` — успех; `1` — ошибки тестов; `2` — подключение/идентичность;
`3` — сетевой вызов вне разрешённого endpoint; `4` — dotenv; `6` — DSN/окружение отклонены
db_guard (например, loopback-DSN при `docker-exec` — `WRONG_HOST`, prod-хост — `PROD_HOST`).
`--self-test` и `check_db_isolation.py --self-test` работают без БД и Docker и покрывают
DSN-guard для обоих режимов (`ALLOWED_DSN_CASES`/`FORBIDDEN_DSN_CASES`).

Release Check v3 считает `pg_integration` / `pg_container` / `network_isolation` / `migrations`
статусами `not_verified`/`blocked`, пока реального прогона на тестовой БД нет; само наличие
`db_integration_last.json` без `tests.ok=true`, `migrations.applied_second_run=[]` и
`isolation.docker.ok=true` статус `ok` не даёт.

## 5. Ограничения

* Реальный запуск (создание контейнера, миграции, 100+ интеграционных тестов на PostgreSQL 17.6) —
  за владельцем/администратором с sudo; агент `guardianbot-agent` не имеет docker/sudo и
  НЕ запускал PG, миграции и интеграционные тесты.
* В режиме docker-exec изменить `.pg-test.env` и `docker-compose.test.yml` должен владелец
  (файлы не переписывались автоматически, чтобы не ослабить `internal: true` и не трогать секреты).
* Если internal-сеть не пропускает loopback DNAT, вариант А не сработает (подключение к
  127.0.0.1:55432 из хоста) — тогда переходят на вариант Б; это проверяется только реальным
  запуском.
