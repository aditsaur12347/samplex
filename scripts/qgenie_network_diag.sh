#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
# QGenie Network Diagnostics Script
# Run this on the Qualcomm target device to troubleshoot DNS/connectivity
# issues when connecting to QGenie API.
# ─────────────────────────────────────────────────────────────────────────────

echo "═══════════════════════════════════════════════════════════════"
echo "  QGenie Network Diagnostics"
echo "  Target: ${QGENIE_API_URL:-https://qgenie-api.qualcomm.com/v1/chat/completions}"
echo "  Date: $(date)"
echo "═══════════════════════════════════════════════════════════════"
echo ""

# Extract hostname from QGENIE_API_URL
API_URL="${QGENIE_API_URL:-https://qgenie-api.qualcomm.com/v1/chat/completions}"
HOSTNAME=$(echo "$API_URL" | sed -e 's|https\?://||' -e 's|/.*||' -e 's|:.*||')
echo "[INFO] Target hostname: $HOSTNAME"
echo ""

# ─── 1. Check DNS Configuration ─────────────────────────────────────────────
echo "─── 1. DNS Configuration ────────────────────────────────────────"
echo ""
echo "[CHECK] /etc/resolv.conf:"
if [ -f /etc/resolv.conf ]; then
    cat /etc/resolv.conf
    echo ""
    NAMESERVERS=$(grep -c "^nameserver" /etc/resolv.conf)
    if [ "$NAMESERVERS" -eq 0 ]; then
        echo "[ERROR] No nameservers configured in /etc/resolv.conf!"
        echo "[FIX]   Add a DNS server:"
        echo "        echo 'nameserver 8.8.8.8' >> /etc/resolv.conf"
        echo "        echo 'nameserver 8.8.4.4' >> /etc/resolv.conf"
    else
        echo "[OK] Found $NAMESERVERS nameserver(s) configured."
    fi
else
    echo "[ERROR] /etc/resolv.conf does not exist!"
    echo "[FIX]   Create it with:"
    echo "        echo 'nameserver 8.8.8.8' > /etc/resolv.conf"
    echo "        echo 'nameserver 8.8.4.4' >> /etc/resolv.conf"
fi
echo ""

# ─── 2. Check /etc/hosts ─────────────────────────────────────────────────────
echo "─── 2. /etc/hosts Entries ───────────────────────────────────────"
echo ""
if [ -f /etc/hosts ]; then
    echo "[CHECK] /etc/hosts contents:"
    cat /etc/hosts
    echo ""
    if grep -qi "$HOSTNAME" /etc/hosts 2>/dev/null; then
        echo "[OK] Found entry for $HOSTNAME in /etc/hosts"
    else
        echo "[INFO] No /etc/hosts entry for $HOSTNAME"
        echo "[TIP]  If DNS doesn't work, you can add a static entry:"
        echo "       echo '<IP_ADDRESS> $HOSTNAME' >> /etc/hosts"
    fi
else
    echo "[WARN] /etc/hosts does not exist."
fi
echo ""

# ─── 3. DNS Resolution Test ─────────────────────────────────────────────────
echo "─── 3. DNS Resolution Test ──────────────────────────────────────"
echo ""

# Try nslookup
if command -v nslookup &>/dev/null; then
    echo "[CHECK] nslookup $HOSTNAME:"
    nslookup "$HOSTNAME" 2>&1
    echo ""
elif command -v host &>/dev/null; then
    echo "[CHECK] host $HOSTNAME:"
    host "$HOSTNAME" 2>&1
    echo ""
elif command -v dig &>/dev/null; then
    echo "[CHECK] dig $HOSTNAME:"
    dig +short "$HOSTNAME" 2>&1
    echo ""
fi

# Try getent (uses system resolver, same as Python)
if command -v getent &>/dev/null; then
    echo "[CHECK] getent hosts $HOSTNAME (system resolver - same as Python uses):"
    RESULT=$(getent hosts "$HOSTNAME" 2>&1)
    if [ $? -eq 0 ]; then
        echo "  $RESULT"
        echo "[OK] System resolver can resolve $HOSTNAME"
    else
        echo "  FAILED: $RESULT"
        echo "[ERROR] System resolver CANNOT resolve $HOSTNAME"
        echo "        This is the same resolver Python's urllib uses."
        echo "        This confirms the DNS issue."
    fi
    echo ""
fi

# Try ping (also tests DNS + basic connectivity)
echo "[CHECK] ping -c 1 $HOSTNAME:"
ping -c 1 -W 5 "$HOSTNAME" 2>&1
PING_RC=$?
echo ""
if [ $PING_RC -eq 0 ]; then
    echo "[OK] Ping successful - DNS works and host is reachable"
elif [ $PING_RC -eq 2 ]; then
    echo "[ERROR] DNS resolution failed for $HOSTNAME"
else
    echo "[WARN] Ping failed (might be blocked by firewall, but DNS might still work)"
fi
echo ""

# ─── 4. Network Interface Status ────────────────────────────────────────────
echo "─── 4. Network Interfaces ───────────────────────────────────────"
echo ""
if command -v ip &>/dev/null; then
    echo "[CHECK] ip addr show (active interfaces):"
    ip addr show | grep -E "^[0-9]+:|inet " | head -20
elif command -v ifconfig &>/dev/null; then
    echo "[CHECK] ifconfig:"
    ifconfig | grep -E "^[a-z]|inet " | head -20
fi
echo ""

# Check default route
echo "[CHECK] Default route:"
if command -v ip &>/dev/null; then
    ip route show default 2>/dev/null
else
    route -n 2>/dev/null | grep "^0.0.0.0" || netstat -rn 2>/dev/null | grep "^0.0.0.0"
fi
ROUTE_RC=$?
echo ""
if [ $ROUTE_RC -ne 0 ]; then
    echo "[ERROR] No default route configured! Device may not have internet access."
fi
echo ""

# ─── 5. Basic Internet Connectivity ─────────────────────────────────────────
echo "─── 5. Internet Connectivity ────────────────────────────────────"
echo ""

# Test DNS to a well-known host first
echo "[CHECK] Can resolve google.com (basic DNS test):"
if command -v getent &>/dev/null; then
    getent hosts google.com 2>&1 && echo "[OK] Basic DNS works" || echo "[ERROR] Cannot resolve google.com - no DNS at all!"
else
    ping -c 1 -W 3 google.com 2>&1 | head -2
fi
echo ""

# Test connectivity to Google DNS (IP-based, no DNS needed)
echo "[CHECK] Connectivity to 8.8.8.8 (Google DNS, no DNS needed):"
ping -c 1 -W 3 8.8.8.8 2>&1 | head -2
if [ $? -eq 0 ]; then
    echo "[OK] Internet connectivity exists (can reach 8.8.8.8)"
else
    echo "[ERROR] Cannot reach 8.8.8.8 - device may have no internet access!"
fi
echo ""

# ─── 6. HTTPS Connectivity Test ──────────────────────────────────────────────
echo "─── 6. HTTPS Connectivity to QGenie API ─────────────────────────"
echo ""

if command -v curl &>/dev/null; then
    echo "[CHECK] curl -v --connect-timeout 10 $API_URL:"
    curl -sS --connect-timeout 10 -o /dev/null -w "HTTP Status: %{http_code}\nTime: %{time_total}s\nIP: %{remote_ip}\n" "$API_URL" 2>&1
    CURL_RC=$?
    echo ""
    if [ $CURL_RC -eq 0 ]; then
        echo "[OK] HTTPS connection successful"
    elif [ $CURL_RC -eq 6 ]; then
        echo "[ERROR] curl error 6: Could not resolve host '$HOSTNAME'"
    elif [ $CURL_RC -eq 7 ]; then
        echo "[ERROR] curl error 7: Failed to connect (host resolved but connection refused/timeout)"
    elif [ $CURL_RC -eq 28 ]; then
        echo "[ERROR] curl error 28: Connection timed out"
    elif [ $CURL_RC -eq 60 ]; then
        echo "[WARN] curl error 60: SSL certificate problem (connectivity works but cert issue)"
    else
        echo "[ERROR] curl failed with exit code: $CURL_RC"
    fi
elif command -v wget &>/dev/null; then
    echo "[CHECK] wget --timeout=10 --spider $API_URL:"
    wget --timeout=10 --spider "$API_URL" 2>&1
else
    echo "[WARN] Neither curl nor wget available for HTTPS test."
    echo "[TIP]  Install curl: apt-get install curl OR opkg install curl"
fi
echo ""

# ─── 7. Proxy Configuration ─────────────────────────────────────────────────
echo "─── 7. Proxy Settings ───────────────────────────────────────────"
echo ""
echo "  http_proxy  = ${http_proxy:-<not set>}"
echo "  https_proxy = ${https_proxy:-<not set>}"
echo "  HTTP_PROXY  = ${HTTP_PROXY:-<not set>}"
echo "  HTTPS_PROXY = ${HTTPS_PROXY:-<not set>}"
echo "  no_proxy    = ${no_proxy:-<not set>}"
echo ""
if [ -z "$http_proxy" ] && [ -z "$https_proxy" ] && [ -z "$HTTP_PROXY" ] && [ -z "$HTTPS_PROXY" ]; then
    echo "[INFO] No proxy configured. If your network requires a proxy:"
    echo "       export https_proxy='http://proxy.qualcomm.com:8080'"
    echo "       export http_proxy='http://proxy.qualcomm.com:8080'"
    echo ""
    echo "       Then restart the server with these variables set."
fi
echo ""

# ─── 8. Python SSL/urllib Test ───────────────────────────────────────────────
echo "─── 8. Python urllib Test (same method as server.py) ────────────"
echo ""
if command -v python3 &>/dev/null; then
    python3 -c "
import urllib.request, urllib.error, ssl, socket, sys

url = '$API_URL'
hostname = '$HOSTNAME'

print(f'  Python version: {sys.version}')
print(f'  SSL version: {ssl.OPENSSL_VERSION}')
print()

# Test 1: DNS resolution
print('[TEST] socket.getaddrinfo() for', hostname)
try:
    addrs = socket.getaddrinfo(hostname, 443)
    print(f'  [OK] Resolved to: {addrs[0][4][0]}')
except socket.gaierror as e:
    print(f'  [ERROR] DNS resolution failed: {e}')
    print(f'  This is the exact error your server.py encounters.')
    print()
    print('  SOLUTIONS:')
    print('  1. Add DNS server: echo \"nameserver 8.8.8.8\" >> /etc/resolv.conf')
    print('  2. Add hosts entry: echo \"<IP> {hostname}\" >> /etc/hosts')
    print('  3. Set proxy: export https_proxy=\"http://proxy:8080\"')
    sys.exit(1)

print()

# Test 2: HTTPS connection
print('[TEST] urllib.request.urlopen() to', url)
try:
    req = urllib.request.Request(url, method='GET')
    with urllib.request.urlopen(req, timeout=15) as resp:
        print(f'  [OK] HTTP {resp.status} - Connection successful')
except urllib.error.HTTPError as e:
    print(f'  [OK-ish] HTTP {e.code} - Server reachable (auth/method error expected)')
except urllib.error.URLError as e:
    print(f'  [ERROR] URLError: {e.reason}')
    if 'Name or service not known' in str(e.reason):
        print('  DNS resolution failed from Python.')
    elif 'certificate' in str(e.reason).lower():
        print('  SSL certificate verification failed.')
        print('  Try: export PYTHONHTTPSVERIFY=0 (not recommended for production)')
except Exception as e:
    print(f'  [ERROR] {type(e).__name__}: {e}')
" 2>&1
else
    echo "[WARN] python3 not found. Cannot run Python-level test."
fi
echo ""

# ─── 9. Summary & Recommendations ───────────────────────────────────────────
echo "═══════════════════════════════════════════════════════════════"
echo "  SUMMARY & RECOMMENDED FIXES"
echo "═══════════════════════════════════════════════════════════════"
echo ""
echo "  If DNS resolution failed, try these fixes (in order):"
echo ""
echo "  Fix 1 — Add DNS servers:"
echo "    echo 'nameserver 8.8.8.8' > /etc/resolv.conf"
echo "    echo 'nameserver 8.8.4.4' >> /etc/resolv.conf"
echo ""
echo "  Fix 2 — If on Qualcomm internal network, use internal DNS:"
echo "    echo 'nameserver 10.0.0.1' > /etc/resolv.conf  # (use your actual DNS IP)"
echo "    # Or check with your IT team for the correct DNS server"
echo ""
echo "  Fix 3 — Add static /etc/hosts entry (if you know the IP):"
echo "    echo '10.x.x.x $HOSTNAME' >> /etc/hosts"
echo ""
echo "  Fix 4 — Set proxy (if network requires it):"
echo "    export https_proxy='http://proxy.qualcomm.com:8080'"
echo "    export http_proxy='http://proxy.qualcomm.com:8080'"
echo "    # Then restart: python3 server.py"
echo ""
echo "  Fix 5 — Use a different/accessible API URL:"
echo "    export QGENIE_API_URL='http://<accessible-host>/v1/chat/completions'"
echo ""
echo "  After applying a fix, restart the server:"
echo "    pkill -f server.py; python3 server.py &"
echo ""
echo "═══════════════════════════════════════════════════════════════"
