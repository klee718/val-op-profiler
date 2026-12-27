#!/usr/bin/env bash
# Start the ValOP Profiler dashboard in this terminal (Ctrl+C or ./stop.sh ends it).
# Usage: ./start.sh            (port 8501)
#        PORT=8600 ./start.sh
#        HOST=0.0.0.0 ./start.sh   (also reachable from your network)
#        DEMO=1 ./start.sh         (synthetic demo league: no GRID data needed)
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"

PORT="${PORT:-8501}"
PIDFILE=".dashboard.pid"

if [[ -f $PIDFILE ]] && grep -qa "app/dashboard.py" "/proc/$(cat "$PIDFILE")/cmdline" 2>/dev/null; then
    echo "Already running (PID $(cat "$PIDFILE")). Run ./stop.sh first." >&2
    exit 1
fi

uv sync --quiet

if [[ -n "${DEMO:-}" ]]; then
    export VALOP_PROCESSED_DIR="${VALOP_PROCESSED_DIR:-data/demo}"
    if [[ ! -f "$VALOP_PROCESSED_DIR/player_rounds.parquet" ]]; then
        echo "Generating the synthetic demo league (about 15 s)..."
        .venv/bin/python -m src.demo.make_demo --out "$VALOP_PROCESSED_DIR"
    fi
fi

if [[ ! -f "${VALOP_PROCESSED_DIR:-data/processed}/player_rounds.parquet" ]]; then
    echo "No processed GRID data found, so the app will open the synthetic demo league." >&2
    echo "To use real data, build it first:  uv run python -m src.pipeline.build_dataset" >&2
fi

echo $$ > "$PIDFILE"   # exec keeps this PID, so it is the dashboard's PID
exec .venv/bin/streamlit run app/dashboard.py --server.port "$PORT" --server.address "${HOST:-localhost}"
