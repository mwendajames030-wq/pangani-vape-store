#!/data/data/com.termux/files/usr/bin/bash
# Start the store locally and open a public Cloudflare tunnel.
cd "$(dirname "$0")" || exit 1

bash start.sh || exit 1
echo
bash tunnel.sh || exit 1
echo
./lan.sh
exit 0
