set -e
cd /opt/guardianbot
if [ ! -s .env ]; then
  APPPW=$(openssl rand -hex 24)
  ADMINPW=$(openssl rand -hex 24)
  sed -e "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$APPPW|" \
      -e "s|^POSTGRES_ADMIN_PASSWORD=.*|POSTGRES_ADMIN_PASSWORD=$ADMINPW|" \
      .env.example > .env.new
  chmod 600 .env.new
  mv .env.new .env
  unset APPPW ADMINPW
fi
chmod 600 .env
wc -c .env
grep -E '^(POSTGRES|APP|LOG)' .env | sed -E 's/(PASSWORD)=.*/\1=<redacted>/'
