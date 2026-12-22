#!/bin/sh
set -e

mkdir -p /run/cups /var/spool/cups /var/log/cups /data
# Fix ownership only when needed (avoid rewriting a large bind mount on every start)
[ "$(stat -c %U /data)" = "pfh" ] || chown -R pfh:pfh /data

# --- CUPS (root; USB passed through from the host) ---
/usr/sbin/cupsd -f &
CUPS_PID=$!
cups_up() { LC_ALL=C lpstat -r 2>/dev/null | grep -q "scheduler is running"; }
for i in $(seq 1 30); do cups_up && break; sleep 0.5; done
cups_up || { echo "CUPS failed to start"; exit 1; }

# --- Hub as unprivileged user `pfh` (member of lpadmin). The hub spawns the built-in
#     agent itself (LOCAL_AGENT_MODE=spawn), so it inherits the same unprivileged user.
cd /srv/server
setpriv --reuid=pfh --regid=pfh --init-groups --inh-caps=-all \
    env HOME=/home/pfh HOST=0.0.0.0 PORT=8000 LOCAL_AGENT_MODE=spawn \
        ADMIN_HOST=0.0.0.0 ADMIN_PORT=8001 TAILNET_BIND=off \
        FORWARDED_ALLOW_IPS="${FORWARDED_ALLOW_IPS:-127.0.0.1}" \
    python -m app &
APP_PID=$!

trap 'kill $APP_PID $CUPS_PID 2>/dev/null' INT TERM

# Exit (Docker restarts us) as soon as either process stops
while kill -0 $CUPS_PID 2>/dev/null && kill -0 $APP_PID 2>/dev/null; do sleep 2; done
kill $APP_PID $CUPS_PID 2>/dev/null || true
exit 1
