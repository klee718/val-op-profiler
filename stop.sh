#!/usr/bin/env bash
# Stop the dashboard started by ./start.sh.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

PIDFILE=".dashboard.pid"

if [[ ! -f $PIDFILE ]]; then
    echo "Not running (no $PIDFILE)."
    exit 0
fi
PID="$(cat "$PIDFILE")"

# Guard against a stale file whose PID now belongs to some other program.
if ! grep -qa "app/dashboard.py" "/proc/$PID/cmdline" 2>/dev/null; then
    rm -f "$PIDFILE"
    echo "Not running (removed stale $PIDFILE)."
    exit 0
fi

kill "$PID"
for _ in {1..50}; do
    if ! kill -0 "$PID" 2>/dev/null; then
        rm -f "$PIDFILE"
        echo "Stopped dashboard (PID $PID)."
        exit 0
    fi
    sleep 0.2
done
echo "PID $PID did not stop within 10s. Force it with: kill -9 $PID" >&2
exit 1
