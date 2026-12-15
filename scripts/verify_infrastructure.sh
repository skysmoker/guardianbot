set -e
cd /opt/guardianbot
set -a; . ./.env; set +a

echo "== 1. PostgreSQL auth from internal network =="
sudo -n docker run --rm --network guardianbot-network -e PGPASSWORD="$POSTGRES_PASSWORD" postgres:17.6 \
  psql -h guardianbot-postgres -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc 'select version()' 2>&1 | head -1

echo "== 2. Roles/databases =="
sudo -n docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" guardianbot-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc \
  "select rolname, rolsuper from pg_roles where rolname='$POSTGRES_USER';"
sudo -n docker exec -e PGPASSWORD="$POSTGRES_PASSWORD" guardianbot-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc \
  "select datname from pg_database where datname='$POSTGRES_DB';"

echo "== 3. Host listeners =="
ss -lnt | grep -E ':(5432|6379)\b' || echo 'no 5432/6379 on host'

echo "== 4. Published ports =="
sudo -n docker port guardianbot-postgres 2>&1 || echo 'postgres: no published ports'

echo "== 5. External access attempt (via host IP) =="
for p in 5432 6379; do
  if timeout 3 bash -c "</dev/tcp/100.70.196.84/$p" 2>/dev/null; then echo "PORT $p OPEN (BAD)"; else echo "port $p closed (ok)"; fi
done

echo "== 6. Redis container absent =="
sudo -n docker ps -a --format '{{.Names}}' | grep -x guardianbot-redis && echo 'REDIS PRESENT (BAD)' || echo 'no guardianbot-redis container (ok)'
sudo -n docker volume ls --format '{{.Name}}' | grep -x guardianbot-redis-data && echo 'REDIS VOLUME PRESENT (BAD)' || echo 'no guardianbot-redis-data volume (ok)'

echo "== 7. Resource usage =="
sudo -n docker stats --no-stream --format '{{.Name}} | {{.CPUPerc}} | {{.MemUsage}} | {{.MemPerc}}' guardianbot-postgres mtproto-proxy
free -m | head -2

echo "== 8. Existing project untouched =="
sudo -n docker ps --format '{{.Names}} | {{.Image}} | {{.Status}} | {{.Ports}}' | grep -E 'mtproto-proxy|guardianbot'
