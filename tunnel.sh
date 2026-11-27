#!/data/data/com.termux/files/usr/bin/bash
# Public tunnel for the store via Cloudflare Quick Tunnel.
# URL is random per run and changes when the tunnel restarts.
cd "$(dirname "$0")" || exit 1

pkill -f "[c]loudflared tunnel" 2>/dev/null
sleep 1

setsid nohup cloudflared tunnel --url http://localhost:5000 --no-autoupdate \
  > tunnel.log 2>&1 < /dev/null &

echo "Starting tunnel..."
for i in $(seq 1 20); do
  URL=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log 2>/dev/null | head -1)
  [ -n "$URL" ] && break
  sleep 1
done

if [ -z "$URL" ]; then
  echo "Tunnel did not come up. Last log:"
  tail -20 tunnel.log
  exit 1
fi

echo "$URL" > tunnel.url
echo "Public: $URL"
echo "Stop:   pkill -f 'cloudflared tunnel'"
exit 0
