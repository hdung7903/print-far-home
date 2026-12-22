#!/usr/bin/env bash
# Real hub + real agent + fake Brother hardware, driven by Playwright (web/playwright.real.config.ts).
#   scripts/e2e-real.sh            build, up, pair, test, collect logs, down
#   KEEP=1 scripts/e2e-real.sh     leave the containers running afterwards
#   SKIP_BUILD=1 ...               reuse already built images
# Ports: print channel 127.0.0.1:18950, admin channel 127.0.0.1:18951 (never 8000/8001/8091).
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"
export PFH_E2E_ADMIN_PASSWORD=${PFH_E2E_ADMIN_PASSWORD:-e2e-admin-password-1234}
export PFH_E2E_SHARE_PASSWORD=${PFH_E2E_SHARE_PASSWORD:-e2e-share-1234}
PRINT=http://127.0.0.1:18950
ADMIN=http://127.0.0.1:18951
DC=(docker compose -f "$ROOT/docker-compose.e2e.yml" -p pfh-e2e)
OUT=${E2E_OUT:-$ROOT/e2e-real-artifacts}
JAR=$(mktemp)
mkdir -p "$OUT"

log() { printf '\n== %s\n' "$*"; }
pwjson() { python3 -c 'import json,sys; print(json.dumps({"password": sys.argv[1]}))' "$1"; }
admin() { # admin METHOD PATH [json]
  curl -fsS -X "$1" -b "$JAR" -c "$JAR" -H "Origin: $ADMIN" -H 'Content-Type: application/json' ${3:+-d "$3"} "$ADMIN$2"
}
collect() {
  log "collecting logs into $OUT"
  "${DC[@]}" logs --no-color > "$OUT/compose.log" 2>&1 || true
  docker exec pfh-e2e-agent-1 sh -c 'cat /var/log/pfh-agent.log /tmp/install.log 2>/dev/null; echo ---; tail -n 100 /var/log/cups/error_log; echo ---; ls -l /var/spool/pfh-out' > "$OUT/agent.log" 2>&1 || true
}
cleanup() {
  rc=$?
  collect
  rm -f "$JAR"
  if [ "${KEEP:-}" = 1 ]; then log "KEEP=1: containers left running (docker compose -f docker-compose.e2e.yml -p pfh-e2e down -v)";
  else "${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true; fi
  exit $rc
}
trap cleanup EXIT

log "build + start (hub image, fake print PC)"
"${DC[@]}" down -v --remove-orphans >/dev/null 2>&1 || true  # always start from a clean, unpaired state
if [ "${SKIP_BUILD:-}" = 1 ]; then "${DC[@]}" up -d --wait; else "${DC[@]}" up -d --build --wait; fi
AGENT=$("${DC[@]}" ps -q agent)

log "admin login"
admin POST /api/login "$(pwjson "$PFH_E2E_ADMIN_PASSWORD")" >/dev/null

log "pairing: open window, run the REAL installer in the print PC, approve the code"
CMD_JSON=$(admin GET '/api/agents/pair-command')
INSTALL=$(printf '%s' "$CMD_JSON" | python3 -c 'import json,sys; print(json.load(sys.stdin)["install"]["linux"].replace("| sudo ", "| ", 1))')
echo "install command: $INSTALL"
docker exec "$AGENT" rm -f /tmp/install.log /tmp/install.rc
docker exec -d "$AGENT" sh -c "{ $INSTALL; } > /tmp/install.log 2>&1; echo \$? > /tmp/install.rc"
CODE=""
for _ in $(seq 1 240); do
  CODE=$(docker exec "$AGENT" sh -c "grep -o 'MÃ GHÉP NỐI:  [A-Z0-9-]*' /tmp/install.log 2>/dev/null | head -n1 | awk '{print \$NF}'" || true)
  [ -n "$CODE" ] && break
  if docker exec "$AGENT" test -f /tmp/install.rc; then docker exec "$AGENT" cat /tmp/install.log; echo "installer ended without a pairing code"; exit 1; fi
  sleep 2
done
[ -n "$CODE" ] || { docker exec "$AGENT" cat /tmp/install.log; echo "no pairing code"; exit 1; }
echo "pairing code: $CODE"
LOOK=$(admin POST /api/agents/pair/lookup "{\"code\":\"$CODE\"}")
PAIR_ID=$(printf '%s' "$LOOK" | python3 -c 'import json,sys; print(json.load(sys.stdin)["pair_id"])')
admin POST /api/agents/pair/approve "{\"pair_id\":\"$PAIR_ID\",\"code\":\"$CODE\",\"name\":\"May in E2E\"}" >/dev/null
for _ in $(seq 1 120); do docker exec "$AGENT" test -f /tmp/install.rc && break; sleep 1; done
RC=$(docker exec "$AGENT" cat /tmp/install.rc 2>/dev/null || echo missing)
docker exec "$AGENT" tail -n 15 /tmp/install.log
[ "$RC" = 0 ] || { echo "installer exit code: $RC"; exit 1; }

log "start the agent (no systemd in the container: same env file + user the service would use)"
docker exec -d "$AGENT" sh -c 'set -a; . /etc/pfh-agent.env; set +a; exec runuser -u pfh-agent -- /opt/pfh-agent/bin/pfh-agent >> /var/log/pfh-agent.log 2>&1'
ONLINE=""
for _ in $(seq 1 90); do
  ONLINE=$(admin GET /api/agents | python3 -c 'import json,sys; a=json.load(sys.stdin); print(1 if any(x.get("online") and x.get("printers") for x in a) else "")')
  [ -n "$ONLINE" ] && break
  sleep 2
done
[ -n "$ONLINE" ] || { docker exec "$AGENT" cat /var/log/pfh-agent.log || true; echo "agent never came online with a printer"; exit 1; }

log "setup wizard is not under test here: mark it done"
admin POST /api/setup/done >/dev/null

log "share password for the user flows"
admin PUT /api/settings/share-password "$(pwjson "$PFH_E2E_SHARE_PASSWORD")" >/dev/null

log "playwright (real-hub projects)"
cd web
[ -d node_modules ] || npm ci
export PFH_E2E_AGENT_CONTAINER=$AGENT PFH_E2E_PRINT_URL=$PRINT PFH_E2E_ADMIN_URL=$ADMIN
npx playwright test -c playwright.real.config.ts "$@"
