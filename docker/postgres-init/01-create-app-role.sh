#!/usr/bin/env bash
# GuardianBot — инициализация PostgreSQL при первом запуске (docker-entrypoint-initdb.d).
# Создаёт прикладную роль без суперправ и владельца БД приложения.
# Суперпользователь (POSTGRES_USER) остаётся только для администрирования.
set -euo pipefail

: "${APP_DB_USER:?APP_DB_USER is not set}"
: "${APP_DB_PASSWORD:?APP_DB_PASSWORD is not set}"
: "${APP_DB_NAME:?APP_DB_NAME is not set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
    DO \$\$
    BEGIN
        IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${APP_DB_USER}') THEN
            CREATE ROLE "${APP_DB_USER}" LOGIN PASSWORD '${APP_DB_PASSWORD}'
                NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT;
        END IF;
    END
    \$\$;
    ALTER DATABASE "${APP_DB_NAME}" OWNER TO "${APP_DB_USER}";
    GRANT ALL PRIVILEGES ON DATABASE "${APP_DB_NAME}" TO "${APP_DB_USER}";
EOSQL

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "${APP_DB_NAME}" <<-EOSQL
    GRANT ALL ON SCHEMA public TO "${APP_DB_USER}";
    ALTER SCHEMA public OWNER TO "${APP_DB_USER}";
EOSQL
