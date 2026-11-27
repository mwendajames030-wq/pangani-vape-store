#!/data/data/com.termux/files/usr/bin/bash
# Pangani Market — start server detached
cd "$(dirname "$0")" || exit 1

pkill -f "[p]ython app.py" 2>/dev/null
sleep 1

setsid nohup python app.py > server.log 2>&1 < /dev/null &
PID=$!
sleep 2

if ! kill -0 "$PID" 2>/dev/null; then
  echo "Failed to start. Last log lines:"
  tail -20 server.log
  exit 1
fi

echo "Pangani running (pid $PID)"
echo "Local:   http://127.0.0.1:5000"

IP=$(ip -4 addr show 2>/dev/null | grep -oE '(inet )10\.[0-9.]+' | awk '{print $2}' | head -1)
[ -z "$IP" ] && IP=$(ifconfig 2>/dev/null | grep -oE 'inet 10\.[0-9.]+' | awk '{print $2}' | head -1)
[ -n "$IP" ] && echo "Network: http://$IP:5000"

echo "Stop:    pkill -f 'python app.py'"
exit 0
