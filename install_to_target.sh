#!/bin/bash
# ─────────────────────────────────────────────────────────────
# Deploy server files to Qualcomm Yocto Target via SCP or ADB
# Run this script on the HOST machine.
# ─────────────────────────────────────────────────────────────
# Usage:
#   ./install_to_target.sh --ssh root@192.168.1.100
#   ./install_to_target.sh --ssh root@192.168.1.100 --port 2222
#   ./install_to_target.sh --adb
# ─────────────────────────────────────────────────────────────

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
TARGET_DIR="/opt/automation_server"
MODE=""
TARGET=""
SSH_PORT=22

# ── Parse arguments ───────────────────────────────────────────
while [[ $# -gt 0 ]]; do
  case "$1" in
    --ssh)   MODE="ssh"; TARGET="$2"; shift 2 ;;
    --adb)   MODE="adb"; shift ;;
    --port)  SSH_PORT="$2"; shift 2 ;;
    --dir)   TARGET_DIR="$2"; shift 2 ;;
    -h|--help)
      echo "Usage:"
      echo "  $0 --ssh <user@ip> [--port <ssh_port>] [--dir <target_dir>]"
      echo "  $0 --adb [--dir <target_dir>]"
      exit 0 ;;
    *) echo "[WARN] Unknown argument: $1"; shift ;;
  esac
done

if [ -z "$MODE" ]; then
  echo "[ERROR] Specify --ssh <user@ip> or --adb"
  echo "  Example: $0 --ssh root@192.168.1.100"
  echo "  Example: $0 --adb"
  exit 1
fi

# Standalone files to push to the target.
FILES=(
  "server.py"
  "run_tests.py"
  "start_server.sh"
  "stop_server.sh"
  "scripts/download_artifacts.sh"
  "scripts/system_info.sh"
  "scripts/device_test.sh"
  "scripts/network_check.sh"
  "scripts/gpio_test.sh"
  "scripts/qgenie_network_diag.sh"
)

# Framework Python modules (AI sample-app test drivers).
# These are required at runtime by run_tests.py / server.py and must be
# present on the target inside <TARGET_DIR>/framework/.
FRAMEWORK_FILES=(
  "framework/__init__.py"
  "framework/config.py"
  "framework/gst_ai_audio_classification.py"
  "framework/gst_ai_classification.py"
  "framework/gst_ai_daisychain_detection_classification.py"
  "framework/gst_ai_daisychain_detection_pose.py"
  "framework/gst_ai_event_encoder.py"
  "framework/gst_ai_face_detection.py"
  "framework/gst_ai_face_recognition.py"
  "framework/gst_ai_meta_data_parser.py"
  "framework/gst_ai_monodepth.py"
  "framework/gst_ai_multi_input_output_object_detection.py"
  "framework/gst_ai_multistream_batch_inference.py"
  "framework/gst_ai_multistream_inference.py"
  "framework/gst_ai_object_detection.py"
  "framework/gst_ai_parallel_inference.py"
  "framework/gst_ai_pose_detection.py"
  "framework/gst_ai_segmentation.py"
  "framework/gst_ai_superresolution.py"
)

echo "============================================"
echo "  Deploying Automation Server to Target"
echo "  Mode      : $MODE"
echo "  Target dir: $TARGET_DIR"
echo "============================================"

# ── SSH / SCP deployment ──────────────────────────────────────
if [ "$MODE" = "ssh" ]; then
  if [ -z "$TARGET" ]; then
    echo "[ERROR] Provide target as user@ip"
    exit 1
  fi

  SSH_OPTS="-p $SSH_PORT -o StrictHostKeyChecking=no -o ConnectTimeout=10"

  echo "[INFO] Creating target directories $TARGET_DIR{,/scripts,/framework} ..."
  ssh $SSH_OPTS "$TARGET" "mkdir -p $TARGET_DIR/scripts $TARGET_DIR/framework" || {
    echo "[ERROR] Cannot connect to $TARGET via SSH"
    exit 1
  }

  echo "[INFO] Copying standalone files..."
  for f in "${FILES[@]}"; do
    src="$SCRIPT_DIR/$f"
    if [ -f "$src" ]; then
      scp -P "$SSH_PORT" -o StrictHostKeyChecking=no "$src" "${TARGET}:${TARGET_DIR}/${f}" && \
        echo "  [OK] $f" || echo "  [FAIL] $f"
    else
      echo "  [SKIP] $f (not found locally)"
    fi
  done

  echo "[INFO] Copying framework/ Python modules..."
  for f in "${FRAMEWORK_FILES[@]}"; do
    src="$SCRIPT_DIR/$f"
    if [ -f "$src" ]; then
      scp -P "$SSH_PORT" -o StrictHostKeyChecking=no "$src" "${TARGET}:${TARGET_DIR}/${f}" && \
        echo "  [OK] $f" || echo "  [FAIL] $f"
    else
      echo "  [SKIP] $f (not found locally)"
    fi
  done

  echo "[INFO] Setting permissions..."
  ssh $SSH_OPTS "$TARGET" "chmod +x $TARGET_DIR/*.sh $TARGET_DIR/scripts/*.sh $TARGET_DIR/server.py $TARGET_DIR/run_tests.py 2>/dev/null; echo done"

  echo ""
  echo "============================================"
  echo "  Deployment complete!"
  echo ""
  echo "  On the TARGET device, run:"
  echo "    cd $TARGET_DIR"
  echo "    python3 server.py"
  echo "  OR:"
  echo "    ./start_server.sh"
  echo "  OR (background):"
  echo "    ./start_server.sh --bg"
  echo ""
  echo "  Then open in HOST browser:"
  echo "    http://<target-ip>:8080"
  echo "============================================"

# ── ADB deployment ────────────────────────────────────────────
elif [ "$MODE" = "adb" ]; then
  if ! command -v adb >/dev/null 2>&1; then
    echo "[ERROR] adb not found. Install Android Platform Tools."
    exit 1
  fi

  echo "[INFO] Checking ADB devices..."
  adb devices

  echo "[INFO] Creating target directories $TARGET_DIR{,/scripts,/framework} ..."
  adb shell "mkdir -p $TARGET_DIR/scripts $TARGET_DIR/framework" || {
    echo "[ERROR] ADB shell failed. Check device connection."
    exit 1
  }

  echo "[INFO] Pushing standalone files..."
  for f in "${FILES[@]}"; do
    src="$SCRIPT_DIR/$f"
    if [ -f "$src" ]; then
      adb push "$src" "$TARGET_DIR/$f" && \
        echo "  [OK] $f" || echo "  [FAIL] $f"
    else
      echo "  [SKIP] $f (not found locally)"
    fi
  done

  echo "[INFO] Pushing framework/ Python modules..."
  for f in "${FRAMEWORK_FILES[@]}"; do
    src="$SCRIPT_DIR/$f"
    if [ -f "$src" ]; then
      adb push "$src" "$TARGET_DIR/$f" && \
        echo "  [OK] $f" || echo "  [FAIL] $f"
    else
      echo "  [SKIP] $f (not found locally)"
    fi
  done

  echo "[INFO] Setting permissions..."
  adb shell "chmod +x $TARGET_DIR/*.sh $TARGET_DIR/scripts/*.sh $TARGET_DIR/server.py $TARGET_DIR/run_tests.py 2>/dev/null; echo done"

  echo ""
  echo "============================================"
  echo "  Deployment complete!"
  echo ""
  echo "  Start server via ADB:"
  echo "    adb shell 'cd $TARGET_DIR && python3 server.py &'"
  echo ""
  echo "  Forward port to host:"
  echo "    adb forward tcp:8080 tcp:8080"
  echo ""
  echo "  Then open in HOST browser:"
  echo "    http://localhost:8080"
  echo "============================================"
fi
