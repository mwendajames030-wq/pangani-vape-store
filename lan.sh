#!/data/data/com.termux/files/usr/bin/bash
# Print a named URL for the store on the local network.
# Uses nip.io, which maps <anything>.<ip>.nip.io back to <ip>.
cd "$(dirname "$0")" || exit 1

IP=$(python - <<'EOF'
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.connect(("8.8.8.8", 80))
    print(s.getsockname()[0])
except OSError:
    print("")
EOF
)

if [ -z "$IP" ]; then
  IP=$(ifconfig 2>/dev/null | grep -oE 'inet 10\.[0-9.]+' | awk '{print $2}' | head -1)
fi

if [ -z "$IP" ]; then
  echo "Could not detect a local IP."
  exit 1
fi

echo "LAN: http://pangani.$IP.nip.io:5000"
exit 0
