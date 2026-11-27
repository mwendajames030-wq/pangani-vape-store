#!/data/data/com.termux/files/usr/bin/bash
# Run the store on a real domain through a Cloudflare named tunnel.
#
# One-time setup (needs a Cloudflare account and the domain on Cloudflare):
#   cloudflared tunnel login
#   cloudflared tunnel create pangani
#   cloudflared tunnel route dns pangani pangani.store
#   cloudflared tunnel route dns pangani www.pangani.store
#
# Then run this script. It builds the config and starts the tunnel detached.

cd "$(dirname "$0")" || exit 1

NAME="pangani"
CFG="cloudflared.yml"
CRED=$(ls "$HOME/.cloudflared/"*.json 2>/dev/null | head -1)

if [ -z "$CRED" ]; then
  echo "No tunnel credentials found."
  echo "Run these once, in order:"
  echo "  cloudflared tunnel login"
  echo "  cloudflared tunnel create $NAME"
  echo "  cloudflared tunnel route dns $NAME pangani.store"
  echo "  cloudflared tunnel route dns $NAME www.pangani.store"
  exit 1
fi

cat > "$CFG" <<EOF
tunnel: $NAME
credentials-file: $CRED
ingress:
  - hostname: pangani.store
    service: http://localhost:5000
  - hostname: www.pangani.store
    service: http://localhost:5000
  - service: http_status:404
EOF

pkill -f "[c]loudflared tunnel" 2>/dev/null
sleep 1

setsid nohup cloudflared tunnel --config "$CFG" run \
  > domain.log 2>&1 < /dev/null &

sleep 5
if pgrep -f "[c]loudflared tunnel" > /dev/null; then
  echo "Tunnel running."
  echo "Live: https://pangani.store"
  echo "Stop: pkill -f 'cloudflared tunnel'"
else
  echo "Tunnel failed. Last log:"
  tail -20 domain.log
  exit 1
fi
exit 0
