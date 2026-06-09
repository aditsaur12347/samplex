#!/bin/bash
# ─────────────────────────────────────────────────────────────
# Start Automation Server on Qualcomm Yocto Target Device
# ─────────────────────────────────────────────────────────────
# Usage:
#   ./start_server.sh           # Start on default port 8080 (foreground)
#   ./start_server.sh 9090      # Start on custom port (foreground)
#   ./start_server.sh --bg      # Start in background (daemon mode)
#   ./start_server.sh 9090 --bg # Custom port + background
# ─────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
SERVER_PY="$SCRIPT_DIR/server.py"
PID_FILE="$SCRIPT_DIR/server.pid"
LOG_FILE="$SCRIPT_DIR/server.log"

# Parse arguments
PORT=8080
BG=0
for arg in "$@"; do
  case "$arg" in
    --bg) BG=1 ;;
    [0-9]*) PORT="$arg" ;;
  esac
done

# ── Check Python ──────────────────────────────────────────────
if command -v python3 >/dev/null 2>&1; then
    PYTHON=python3
elif command -v python >/dev/null 2>&1; then
    PYTHON=python
else
    echo "[ERROR] Python not found. Please install Python 3."
    exit 1
fi

echo "[INFO] Python: $($PYTHON --version 2>&1)"
echo "[INFO] Server script: $SERVER_PY"

# ── Check if already running ──────────────────────────────────
if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE")
    if kill -0 "$OLD_PID" 2>/dev/null; then
        echo "[WARN] Server already running with PID $OLD_PID"
        echo "[WARN] Run ./stop_server.sh first, or use a different port."
        exit 1
    else
        rm -f "$PID_FILE"
    fi
fi

# ── Get device IP for display ─────────────────────────────────
get_ip() {
    ip route get 1 2>/dev/null | awk '{print $7; exit}' 2>/dev/null \
    || hostname -I 2>/dev/null | awk '{print $1}' \
    || echo "<device-ip>"
}

# ── Background mode ───────────────────────────────────────────
if [ "$BG" -eq 1 ]; then
    echo "[INFO] Starting server in background on port $PORT..."
    cd "$SCRIPT_DIR"
    # Patch port in server.py if different from default
    if [ "$PORT" != "8080" ]; then
        sed -i "s/^PORT = .*/PORT = $PORT/" "$SERVER_PY" 2>/dev/null
    fi
    nohup $PYTHON "$SERVER_PY" > "$LOG_FILE" 2>&1 &
    echo $! > "$PID_FILE"
    sleep 2
    if kill -0 "$(cat $PID_FILE)" 2>/dev/null; then
        IP=$(get_ip)
        echo "[OK]   Server started successfully."
        echo "[OK]   PID      : $(cat $PID_FILE)"
        echo "[OK]   Log file : $LOG_FILE"
        echo "[OK]   Access   : http://${IP}:${PORT}"
        echo ""
        echo "       Open the URL above in your HOST machine browser."
    else
        echo "[ERROR] Server failed to start. Check $LOG_FILE"
        cat "$LOG_FILE" 2>/dev/null
        exit 1
    fi
else
    # ── Foreground mode ───────────────────────────────────────
    if [ "$PORT" != "8080" ]; then
        sed -i "s/^PORT = .*/PORT = $PORT/" "$SERVER_PY" 2>/dev/null
    fi
    cd "$SCRIPT_DIR"
    exec $PYTHON "$SERVER_PY"
fi
