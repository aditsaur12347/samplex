#!/bin/bash
# ─────────────────────────────────────────────────────────────
# System Information Script - Qualcomm Yocto Target
# ─────────────────────────────────────────────────────────────

echo "============================================"
echo "  QUALCOMM YOCTO TARGET - SYSTEM INFO"
echo "  $(date)"
echo "============================================"

echo ""
echo "── Kernel & OS ──────────────────────────────"
uname -a
cat /etc/os-release 2>/dev/null || echo "No os-release found"

echo ""
echo "── CPU Information ──────────────────────────"
cat /proc/cpuinfo | grep -E "Hardware|model name|processor|BogoMIPS" | sort -u

echo ""
echo "── Memory ───────────────────────────────────"
free -h

echo ""
echo "── Disk Usage ───────────────────────────────"
df -h

echo ""
echo "── Network Interfaces ───────────────────────"
ip addr show 2>/dev/null || ifconfig 2>/dev/null || echo "No network tools found"

echo ""
echo "── Running Processes (top 15) ───────────────"
ps aux 2>/dev/null | head -16

echo ""
echo "── Uptime ───────────────────────────────────"
uptime

echo ""
echo "── Temperature (if available) ───────────────"
for zone in /sys/class/thermal/thermal_zone*/temp; do
  if [ -f "$zone" ]; then
    t=$(cat "$zone")
    echo "  $zone: $(echo "scale=1; $t/1000" | bc 2>/dev/null || echo $t) °C"
  fi
done 2>/dev/null || echo "Temperature sensors not available"

echo ""
echo "============================================"
echo "  END OF SYSTEM INFO"
echo "============================================"
