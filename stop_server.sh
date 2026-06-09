#!/bin/bash
# ─────────────────────────────────────────────────────────────
# Stop the Automation Server (background mode)
# ─────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PID_FILE="$SCRIPT_DIR/server.pid"

if [ -f "$PID_FILE" ]; then
    PID=$(cat "$PID_FILE")
    if kill -0 "$PID" 2>/dev/null; then
        kill "$PID"
        rm -f "$PID_FILE"
        echo "[OK] Server (PID $PID) stopped."
    else
        echo "[WARN] Server not running (stale PID file). Cleaning up."
        rm -f "$PID_FILE"
    fi
else
    # Try to find and kill by process name
    PIDS=$(pgrep -f "server.py" 2>/dev/null)
    if [ -n "$PIDS" ]; then
        echo "$PIDS" | xargs kill
        echo "[OK] Killed server process(es): $PIDS"
    else
        echo "[INFO] No server process found."
    fi
fi
