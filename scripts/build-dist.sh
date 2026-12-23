#!/bin/sh
# Build web/dist and dist/agent/ (pfh_agent.tar.gz + install scripts). Run from anywhere.
# Usage: scripts/build-dist.sh [--skip-web]
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
SKIP_WEB=0
[ "${1:-}" = "--skip-web" ] && SKIP_WEB=1

log() { printf '==> %s\n' "$*"; }

if [ "$SKIP_WEB" -eq 0 ]; then
  command -v npm >/dev/null 2>&1 || { echo "Cần npm (Node.js >= 18) để build web"; exit 1; }
  log "Build web"
  (cd "$ROOT/web" && npm ci --ignore-scripts && npm run build)
fi

log "Đóng gói agent"
OUT="$ROOT/dist/agent"
rm -rf "$OUT"
mkdir -p "$OUT"
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/pfh-agent"
# copy then prune, so we do not depend on GNU tar --transform (works on macOS too)
(cd "$ROOT/agent" && tar -cf - --exclude=tests --exclude=__pycache__ --exclude=.pytest_cache --exclude='*.pyc' --exclude='*.egg-info' .) \
  | (cd "$STAGE/pfh-agent" && tar -xf -)
(cd "$STAGE" && tar -czf "$OUT/pfh_agent.tar.gz" pfh-agent)
# wheel for self-update (installed with --no-deps --no-index: no setuptools needed on the agent machine)
PY=$(command -v python3 || command -v python)
"$PY" -m pip wheel --no-deps -q -w "$OUT" "$STAGE/pfh-agent" || echo "!! Không build được wheel: agent sẽ không tự cập nhật được"
"$PY" "$ROOT/scripts/sign-wheel.py" "$OUT" || echo "!! Ký wheel lỗi"
cp "$ROOT/agent/install.sh" "$ROOT/agent/install.ps1" "$OUT/"
sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/agent/pfh_agent/__init__.py" > "$OUT/VERSION"
if command -v sha256sum >/dev/null 2>&1; then h=$(sha256sum "$OUT/pfh_agent.tar.gz" | cut -d' ' -f1)
else h=$(shasum -a 256 "$OUT/pfh_agent.tar.gz" | cut -d' ' -f1); fi
log "Xong: $OUT/pfh_agent.tar.gz (sha256 $h)"
