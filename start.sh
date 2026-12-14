#!/usr/bin/env bash
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
export ISSUE_DISCOVERY_WINDOW_MINUTES=4320

PORT="$(.venv/bin/python -c 'from config.settings import settings; print(settings.api_port)')"
RESET_VIEWED=0
for arg in "$@"; do
  [ "$arg" = "--reset-viewed" ] && RESET_VIEWED=1
done

# Stop anything already serving this app.
lsof -ti ":$PORT" 2>/dev/null | xargs kill -9 2>/dev/null || true
[ -f .daemon.pid ] && kill "$(cat .daemon.pid)" 2>/dev/null || true
[ -f .api.pid ] && kill "$(cat .api.pid)" 2>/dev/null || true
sleep 1

# Clear stale bytecode.
find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
find . -type f -name "*.pyc" -delete 2>/dev/null || true

# Opt-in only: by default, keep previously viewed issues hidden.
if [ "$RESET_VIEWED" -eq 1 ]; then
  echo "Resetting viewed_at..."
  .venv/bin/python -c "
from db.store import init_db, get_connection; init_db()
with get_connection() as c:
    c.execute('UPDATE issues SET viewed_at = NULL')
" 2>/dev/null || true
fi

echo "Starting daemon..."
nohup .venv/bin/python -m daemon.main >> data/daemon.out.log 2>&1 &
echo $! > .daemon.pid

echo "Starting API server..."
nohup .venv/bin/uvicorn api.main:app --host 127.0.0.1 --port "$PORT" >> data/api.log 2>&1 &
echo $! > .api.pid

for _ in $(seq 1 20); do
  curl -sf "http://127.0.0.1:$PORT/api/health" >/dev/null 2>&1 && break
  sleep 0.5
done

echo "Ready at http://localhost:$PORT (use --reset-viewed to re-show seen issues)"
