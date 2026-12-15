set -e
cd /opt/guardianbot

# 1. Загружаем обновлённые файлы запуска
sed -i 's/\r$//' docker/postgres-init/01-create-app-role.sh
chmod 755 docker/postgres-init/01-create-app-role.sh

# 2. Полностью удаляем ранее созданный (пустой) инстанс GuardianBot и его том
sudo -n docker compose down --remove-orphans 2>&1 | tail -3
sudo -n docker volume rm guardianbot-postgres-data 2>&1

# 3. Обновляем .env: пересоздаём с двумя паролями (без печати)
rm -f .env
bash scripts/init_env.sh

# 4. Проверка конфигурации и запуск
docker compose config -q && echo CONFIG_OK
sudo -n docker compose up -d 2>&1 | tail -6

# 5. Ожидание healthy
for i in $(seq 1 30); do
  S=$(sudo -n docker inspect -f '{{.State.Health.Status}}' guardianbot-postgres 2>/dev/null || echo none)
  [ "$S" = "healthy" ] && break
  sleep 2
done
echo "health: $S"
sudo -n docker ps --format '{{.Names}} | {{.Status}} | {{.Ports}}'
