#!/bin/sh
set -e

mkdir -p /run/cups /var/spool/cups /var/log/cups /data
# Fix ownership only when needed (avoid rewriting a large bind mount on every start)
[ "$(stat -c %U /data)" = "pfh" ] || chown -R pfh:pfh /data
# Drop root for everything except cupsd
AS_PFH="setpriv --reuid=pfh --regid=pfh --init-groups --inh-caps=-all env HOME=/home/pfh"

# --- CUPS (inside the container; USB passed through from the host) ---
/usr/sbin/cupsd -f &
CUPS_PID=$!
for i in $(seq 1 30); do lpstat -r >/dev/null 2>&1 && break; sleep 0.5; done
lpstat -r || { echo "CUPS failed to start"; exit 1; }

# --- Hub ---
# Built-in agent token: random per container start, the hub upserts its hash on boot.
if [ "${ENABLE_LOCAL_AGENT:-true}" = "true" ] && [ -z "${LOCAL_AGENT_TOKEN:-}" ]; then
    LOCAL_AGENT_TOKEN=$(python -c 'import secrets;print(secrets.token_urlsafe(32))')
fi
export LOCAL_AGENT_TOKEN

cd /srv/server
# Only trust X-Forwarded-* from the reverse proxy (set FORWARDED_ALLOW_IPS to its address)
$AS_PFH uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers \
    --forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}" &
APP_PID=$!
PIDS="$CUPS_PID $APP_PID"

# --- Built-in agent: prints on Brother printers plugged into THIS machine ---
if [ "${ENABLE_LOCAL_AGENT:-true}" = "true" ]; then
    for i in $(seq 1 30); do
        python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/healthz')" 2>/dev/null && break
        sleep 0.5
    done
    PFH_SERVER=http://127.0.0.1:8000 PFH_TOKEN="$LOCAL_AGENT_TOKEN" $AS_PFH python -m pfh_agent &
    PIDS="$PIDS $!"
fi

trap 'kill $PIDS 2>/dev/null' INT TERM

# Exit (Docker restarts us) as soon as any process stops
while true; do
    for p in $PIDS; do
        kill -0 "$p" 2>/dev/null || { echo "process $p exited"; kill $PIDS 2>/dev/null || true; exit 1; }
    done
    sleep 2
done
