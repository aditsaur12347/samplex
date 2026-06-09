#!/bin/bash
# ─────────────────────────────────────────────────────────────
# Device Functional Test Script - Qualcomm Yocto Target
# ─────────────────────────────────────────────────────────────

PASS=0
FAIL=0
WARN=0

pass() { echo "[PASS] $1"; PASS=$((PASS+1)); }
fail() { echo "[FAIL] $1"; FAIL=$((FAIL+1)); }
warn() { echo "[WARN] $1"; WARN=$((WARN+1)); }

echo "============================================"
echo "  QUALCOMM YOCTO DEVICE FUNCTIONAL TEST"
echo "  $(date)"
echo "============================================"

echo ""
echo "── Kernel Check ─────────────────────────────"
KERNEL=$(uname -r)
if [ -n "$KERNEL" ]; then pass "Kernel running: $KERNEL"; else fail "Cannot read kernel version"; fi

echo ""
echo "── Filesystem Check ─────────────────────────"
if mount | grep -q "on / "; then pass "Root filesystem mounted"; else fail "Root filesystem issue"; fi
if [ -d /proc ]; then pass "/proc filesystem available"; else fail "/proc not available"; fi
if [ -d /sys  ]; then pass "/sys filesystem available"; else fail "/sys not available"; fi
if [ -d /dev  ]; then pass "/dev filesystem available"; else fail "/dev not available"; fi

echo ""
echo "── Network Check ────────────────────────────"
if ip link show 2>/dev/null | grep -q "UP"; then
  pass "Network interface(s) UP"
else
  warn "No network interfaces UP (or ip command not available)"
fi

if ping -c 1 -W 2 8.8.8.8 >/dev/null 2>&1; then
  pass "Internet connectivity (ping 8.8.8.8)"
else
  warn "No internet connectivity (expected in isolated lab)"
fi

echo ""
echo "── Storage Check ────────────────────────────"
ROOT_USAGE=$(df / | tail -1 | awk '{print $5}' | tr -d '%')
if [ "$ROOT_USAGE" -lt 90 ] 2>/dev/null; then
  pass "Root partition usage: ${ROOT_USAGE}%"
else
  warn "Root partition usage high: ${ROOT_USAGE}%"
fi

echo ""
echo "── Device Nodes ─────────────────────────────"
for dev in /dev/null /dev/zero /dev/urandom; do
  if [ -e "$dev" ]; then pass "$dev exists"; else fail "$dev missing"; fi
done

# Check for Qualcomm-specific devices
for dev in /dev/video0 /dev/dsp /dev/snd/controlC0; do
  if [ -e "$dev" ]; then pass "Device found: $dev"; else warn "Device not found: $dev (may be optional)"; fi
done

echo ""
echo "── Python Check ─────────────────────────────"
if python3 --version >/dev/null 2>&1; then
  pass "Python3 available: $(python3 --version 2>&1)"
elif python --version >/dev/null 2>&1; then
  pass "Python available: $(python --version 2>&1)"
else
  fail "Python not found"
fi

echo ""
echo "── Memory Threshold Check ───────────────────"
MEM_FREE=$(grep MemAvailable /proc/meminfo | awk '{print $2}')
if [ "$MEM_FREE" -gt 51200 ] 2>/dev/null; then
  pass "Available memory: $((MEM_FREE/1024)) MB (>50 MB threshold)"
else
  warn "Low available memory: $((MEM_FREE/1024)) MB"
fi

echo ""
echo "============================================"
echo "  TEST SUMMARY"
echo "  PASS: $PASS  |  FAIL: $FAIL  |  WARN: $WARN"
echo "============================================"

[ "$FAIL" -eq 0 ] && exit 0 || exit 1
