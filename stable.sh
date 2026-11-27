#!/data/data/com.termux/files/usr/bin/bash
# Serve the store on a permanent ngrok domain.
#
# One-time setup:
#   1. Sign up free at https://dashboard.ngrok.com
#   2. Copy your authtoken from the dashboard, then:
#        ngrok config add-authtoken YOUR_TOKEN
#   3. In the dashboard: Domains -> New Domain -> claim the free one
#      (looks like pangani.ngrok-free.app)
#
# Then:
#   ./stable.sh pangani.ngrok-free.app
#
# The URL never changes. It is remembered in .ngrok-domain, so
# supervise.sh keeps using it after reboots.

cd "$(dirname "$0")" || exit 1

DOMAIN="${1:-}"
if [ -z "$DOMAIN" ]; then
  if [ -f .ngrok-domain ]; then
    DOMAIN=$(cat .ngrok-domain)
  else
    echo "usage: ./stable.sh your-name.ngrok-free.app"
    exit 1
  fi
fi

if ! ngrok config check >/dev/null 2>&1; then
  echo "ngrok has no authtoken yet."
  echo "  ngrok config add-authtoken YOUR_TOKEN"
  exit 1
fi

echo "$DOMAIN" > .ngrok-domain

pkill -f "[n]grok http" 2>/dev/null
pkill -f "[c]loudflared tunnel" 2>/dev/null
sleep 1

setsid nohup ngrok http 5000 --url "https://$DOMAIN" --log=stdout \
  > ngrok.log 2>&1 < /dev/null &

sleep 5

if pgrep -f "[n]grok http" >/dev/null; then
  echo "https://$DOMAIN" > stable.url
  echo "Permanent: https://$DOMAIN"
  echo "Stop:      pkill -f 'ngrok http'"
else
  echo "ngrok did not start. Last log:"
  tail -15 ngrok.log
  exit 1
fi
