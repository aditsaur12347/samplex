#!/bin/bash
# ─────────────────────────────────────────────────────────────
# Network Diagnostics Script - Qualcomm Yocto Target
# ─────────────────────────────────────────────────────────────

echo "============================================"
echo "  NETWORK DIAGNOSTICS"
echo "  $(date)"
echo "============================================"

echo ""
echo "── Interfaces ───────────────────────────────"
ip addr show 2>/dev/null || ifconfig -a 2>/dev/null || echo "No ip/ifconfig available"

echo ""
echo "── Routing Table ────────────────────────────"
ip route show 2>/dev/null || route -n 2>/dev/null || echo "No routing info available"

echo ""
echo "── DNS Configuration ────────────────────────"
cat /etc/resolv.conf 2>/dev/null || echo "No resolv.conf"

echo ""
echo "── Active Connections / Listening Ports ─────"
ss -tuln 2>/dev/null || netstat -tuln 2>/dev/null || echo "No ss/netstat available"

echo ""
echo "── Ping Tests ───────────────────────────────"
for host in 127.0.0.1 192.168.1.1 8.8.8.8; do
  if ping -c 2 -W 2 "$host" >/dev/null 2>&1; then
    echo "  [OK]  $host reachable"
  else
    echo "  [--]  $host unreachable"
  fi
done

echo ""
echo "── Hostname ─────────────────────────────────"
hostname
hostname -I 2>/dev/null || echo "(hostname -I not available)"

echo ""
echo "============================================"
echo "  END OF NETWORK DIAGNOSTICS"
echo "============================================"
