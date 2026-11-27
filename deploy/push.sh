#!/usr/bin/env bash
# Push the app to a VPS and restart it.
# Usage: ./deploy/push.sh ubuntu@your-server
set -euo pipefail

TARGET="${1:?usage: push.sh user@host}"
DEST="/srv/pangani"

ssh "$TARGET" "sudo mkdir -p $DEST && (sudo chown -R pangani:pangani $DEST || true)"

rsync -az --delete --rsync-path="sudo rsync" \
  --exclude 'store.db*' \
  --exclude 'data/' \
  --exclude 'static/uploads/' \
  --exclude '__pycache__' \
  --exclude '.venv' \
  --exclude 'server.log' \
  --exclude 'tunnel.log' \
  --exclude 'domain.log' \
  --exclude 'ngrok.log' \
  --exclude 'supervise.log' \
  ./ "$TARGET:$DEST/"

ssh "$TARGET" "sudo chown -R pangani:pangani $DEST || true"

echo "Code synced to $TARGET:$DEST"

if ssh "$TARGET" "test -d $DEST/.venv"; then
  ssh "$TARGET" "cd $DEST && sudo -u pangani .venv/bin/pip install -q -r requirements.txt && sudo systemctl restart pangani && sudo systemctl --no-pager --lines=0 status pangani"
  echo "Restarted."
else
  echo "First run. Now on the server:"
  echo "  cd $DEST && sudo bash deploy/bootstrap.sh panganivapes.store"
fi
