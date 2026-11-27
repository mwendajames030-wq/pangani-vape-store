#!/usr/bin/env bash
# First-run setup for the Pangani store on a fresh Ubuntu VPS.
# Run as root from the app directory:
#   sudo bash deploy/bootstrap.sh panganivapes.store
#
# Idempotent: safe to re-run. Keeps the database and uploads.
set -euo pipefail

DOMAIN="${1:-}"
APP_DIR="/srv/pangani"
APP_USER="pangani"
ENV_FILE="/etc/pangani.env"
UNIT="/etc/systemd/system/pangani.service"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run with sudo." >&2
  exit 1
fi

if [ ! -f "$APP_DIR/app.py" ]; then
  echo "App not found in $APP_DIR. Run deploy/push.sh first." >&2
  exit 1
fi

echo "==> packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3-venv python3-pip nginx rsync sqlite3 curl \
  iptables-persistent certbot python3-certbot-nginx >/dev/null

echo "==> user and permissions"
id -u "$APP_USER" >/dev/null 2>&1 || adduser --system --group --home "$APP_DIR" --no-create-home "$APP_USER"
mkdir -p "$APP_DIR/static/uploads" "$APP_DIR/data"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

echo "==> python environment"
[ -d "$APP_DIR/.venv" ] || sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q --upgrade pip
sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

echo "==> secrets"
if [ ! -f "$ENV_FILE" ]; then
  SECRET=$(python3 -c "import secrets; print(secrets.token_hex(32))")
  ADMIN_PW=$(python3 -c "import secrets,string; a=string.ascii_letters+string.digits; print(''.join(secrets.choice(a) for _ in range(20)))")
  cat > "$ENV_FILE" <<EOF
PANGA_SECRET=$SECRET
PANGA_ADMIN_USER=admin
PANGA_ADMIN_PASSWORD=$ADMIN_PW
PANGA_DB=$APP_DIR/data/store.db
PANGA_UPLOADS=$APP_DIR/static/uploads
EOF
  chmod 600 "$ENV_FILE"
  echo "    admin password written to $ENV_FILE"
else
  echo "    keeping existing $ENV_FILE"
fi

set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

echo "==> database"
SEED_ENV=""
if [ ! -f "$PANGA_DB" ]; then
  SEED_ENV="PANGA_SEED=1"
  echo "    seeding demo catalog"
fi
sudo -u "$APP_USER" sh -c "cd $APP_DIR && $SEED_ENV $APP_DIR/.venv/bin/python -c 'import wsgi'"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data" "$APP_DIR/static/uploads"

echo "==> systemd"
cat > "$UNIT" <<EOF
[Unit]
Description=Pangani Market
After=network.target

[Service]
Type=simple
User=$APP_USER
Group=$APP_USER
WorkingDirectory=$APP_DIR
EnvironmentFile=$ENV_FILE
ExecStart=$APP_DIR/.venv/bin/gunicorn -c gunicorn.conf.py wsgi:app
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable pangani >/dev/null
systemctl restart pangani

echo "==> firewall"
iptables -C INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null || iptables -I INPUT -p tcp --dport 80 -j ACCEPT
iptables -C INPUT -p tcp --dport 443 -j ACCEPT 2>/dev/null || iptables -I INPUT -p tcp --dport 443 -j ACCEPT
netfilter-persistent save >/dev/null 2>&1 || true

echo "==> nginx"
if [ -n "$DOMAIN" ]; then
  cat > /etc/nginx/sites-available/pangani <<EOF
server {
    listen 80;
    server_name $DOMAIN www.$DOMAIN;

    client_max_body_size 6m;

    location /static/ {
        alias $APP_DIR/static/;
        expires 30d;
        add_header Cache-Control "public";
    }

    location / {
        proxy_pass http://127.0.0.1:5000;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
    }
}
EOF
else
  sed "s#/srv/pangani#$APP_DIR#g" "$APP_DIR/deploy/nginx.conf" \
    > /etc/nginx/sites-available/pangani
fi
ln -sf /etc/nginx/sites-available/pangani /etc/nginx/sites-enabled/pangani
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl reload nginx

sleep 2
if systemctl is-active --quiet pangani; then
  echo
  echo "==> running"
  echo "    local:  http://127.0.0.1:5000"
  [ -n "$DOMAIN" ] && echo "    public: http://$DOMAIN"
  echo "    admin password: $(grep PANGA_ADMIN_PASSWORD "$ENV_FILE" | cut -d= -f2)"
  echo
  echo "Next: point DNS at this server, then run:"
  [ -n "$DOMAIN" ] && echo "    certbot --nginx -d $DOMAIN -d www.$DOMAIN"
else
  echo "Service failed. Logs:"
  journalctl -u pangani -n 40 --no-pager
  exit 1
fi
