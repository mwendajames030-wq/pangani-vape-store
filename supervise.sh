#!/data/data/com.termux/files/usr/bin/bash
# Keeps the store and its tunnel alive.
# Run detached:  setsid nohup bash supervise.sh > supervise.log 2>&1 &
cd "$(dirname "$0")" || exit 1

while true; do
  if ! pgrep -f "[p]ython app.py" >/dev/null; then
    bash start.sh >> supervise.log 2>&1
  fi

  if [ -f .ngrok-domain ]; then
    if ! pgrep -f "[n]grok http" >/dev/null; then
      bash stable.sh >> supervise.log 2>&1
    fi
  else
    if ! pgrep -f "[c]loudflared tunnel" >/dev/null; then
      bash tunnel.sh >> supervise.log 2>&1
    fi
  fi

  sleep 30
done
