#!/bin/sh
# Print Far Home - native all-in-one installer (hub + built-in agent) for macOS.
# Run from a repo checkout with sudo as an ADMIN user:   sudo sh packaging/macos/install.sh [options]
#   --listen 127.0.0.1|0.0.0.0   address the hub binds to (default 127.0.0.1; kept on rerun)
#   --port N                     TCP port (default 8080)
#   --public-url URL             public https URL (sets PUBLIC_URL)
#   --with-office                install LibreOffice with Homebrew (cask) if missing
#   --uninstall [--purge]        remove the LaunchDaemon and /usr/local/pfh (keeps config/data unless --purge)
# The daemon runs as a dedicated hidden, non-admin service account (_pfh); SUDO_USER is only used to run
# brew/npm unprivileged. CUPS queues are NOT auto-created (PFH_AUTO_SETUP=false): the agent uses existing queues.
set -eu

APP=/usr/local/pfh
CONF_DIR=/usr/local/etc/pfh
ENV_FILE=$CONF_DIR/pfh.env
DATA=/usr/local/var/pfh
LOG=/usr/local/var/log/pfh.log
SVC_USER=_pfh
SVC_GROUP=_pfh
LABEL=vn.printfarhome.hub
PLIST=/Library/LaunchDaemons/$LABEL.plist

LISTEN=""; PORT=""; PUBLIC_URL=""; WITH_OFFICE=0; UNINSTALL=0; PURGE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --listen) LISTEN=${2:?--listen cần giá trị}; shift 2 ;;
    --port) PORT=${2:?--port cần giá trị}; shift 2 ;;
    --public-url) PUBLIC_URL=${2:?--public-url cần giá trị}; shift 2 ;;
    --with-office) WITH_OFFICE=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    --purge) PURGE=1; shift ;;
    -h|--help) sed -n '2,10p' "$0"; exit 0 ;;
    *) echo "Tham số không hợp lệ: $1"; exit 1 ;;
  esac
done

log() { printf '==> %s\n' "$*"; }
warn() { printf 'CẢNH BÁO: %s\n' "$*" >&2; }
die() { printf 'LỖI: %s\n' "$*" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

[ "$(uname -s)" = "Darwin" ] || die "Script này chỉ dành cho macOS."
[ "$(id -u)" -eq 0 ] || die "Hãy chạy bằng sudo."

# Refuse to operate on symlinked paths (we run as root and chown/touch them).
no_symlink() {
  for p in "$@"; do
    [ ! -L "$p" ] || die "$p là symlink - từ chối thao tác (kiểm tra và xoá symlink rồi chạy lại)."
  done
}

# Pick a free numeric id in 400-499 that is unused as both a UID and a GID.
free_id() {
  used=$( { dscl . -list /Users UniqueID; dscl . -list /Groups PrimaryGroupID; } 2>/dev/null | awk '{print $2}')
  n=499
  while [ "$n" -ge 400 ]; do
    echo "$used" | grep -qx "$n" || { echo "$n"; return 0; }
    n=$((n-1))
  done
  return 1
}

ensure_service_account() {
  if dscl . -read "/Groups/$SVC_GROUP" PrimaryGroupID >/dev/null 2>&1; then
    GID_V=$(dscl . -read "/Groups/$SVC_GROUP" PrimaryGroupID | awk '{print $2}')
  else
    GID_V=$(free_id) || die "Không tìm được GID trống trong 400-499."
    dscl . -create "/Groups/$SVC_GROUP"
    dscl . -create "/Groups/$SVC_GROUP" PrimaryGroupID "$GID_V"
    dscl . -create "/Groups/$SVC_GROUP" RealName "Print Far Home service"
    dscl . -create "/Groups/$SVC_GROUP" Password '*'
  fi
  if ! dscl . -read "/Users/$SVC_USER" UniqueID >/dev/null 2>&1; then
    UID_V=$(free_id) || die "Không tìm được UID trống trong 400-499."
    dscl . -create "/Users/$SVC_USER"
    dscl . -create "/Users/$SVC_USER" UserShell /usr/bin/false
    dscl . -create "/Users/$SVC_USER" RealName "Print Far Home service"
    dscl . -create "/Users/$SVC_USER" UniqueID "$UID_V"
    dscl . -create "/Users/$SVC_USER" PrimaryGroupID "$GID_V"
    dscl . -create "/Users/$SVC_USER" NFSHomeDirectory /var/empty
    dscl . -create "/Users/$SVC_USER" Password '*'
    dscl . -create "/Users/$SVC_USER" IsHidden 1
    log "Đã tạo tài khoản dịch vụ ẩn $SVC_USER (uid $UID_V, không phải admin)"
  fi
  # never let the service account be an admin (CUPS SystemGroup = admin would grant it root-equivalent power)
  dscl . -delete /Groups/admin GroupMembership "$SVC_USER" 2>/dev/null || true
  id -Gn "$SVC_USER" 2>/dev/null | tr ' ' '\n' | grep -qx admin && die "$SVC_USER thuộc nhóm admin - từ chối."
  return 0
}

unload_daemon() {
  launchctl bootout "system/$LABEL" 2>/dev/null || launchctl unload "$PLIST" 2>/dev/null || true
}

if [ "$UNINSTALL" -eq 1 ]; then
  log "Gỡ Print Far Home"
  unload_daemon
  rm -f "$PLIST"
  rm -rf "$APP"
  if [ "$PURGE" -eq 1 ]; then
    rm -rf "$CONF_DIR" "$DATA" "$LOG"
    dscl . -delete "/Users/$SVC_USER" 2>/dev/null || true
    dscl . -delete "/Groups/$SVC_GROUP" 2>/dev/null || true
    log "Đã xoá cả cấu hình, dữ liệu, log và tài khoản $SVC_USER."
  else
    log "Giữ lại $CONF_DIR, $DATA và $LOG (thêm --purge để xoá)."
  fi
  exit 0
fi

RUN_USER=${SUDO_USER:-}
[ -n "$RUN_USER" ] && [ "$RUN_USER" != root ] || die "Hãy chạy bằng 'sudo' từ tài khoản admin thường (không phải đăng nhập trực tiếp bằng root)."
id -Gn "$RUN_USER" | tr ' ' '\n' | grep -qx admin || die "Tài khoản $RUN_USER không thuộc nhóm admin."

case "$LISTEN" in ""|127.0.0.1|0.0.0.0) ;; *) die "--listen chỉ nhận 127.0.0.1 hoặc 0.0.0.0" ;; esac
case "$PORT" in
  "") ;;
  *[!0-9]*) die "--port phải là số" ;;
  *) [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "--port ngoài khoảng 1-65535" ;;
esac
case "$PUBLIC_URL" in ""|http://*|https://*) ;; *) die "--public-url phải bắt đầu bằng http:// hoặc https://" ;; esac

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
[ -d "$ROOT/server/app" ] && [ -d "$ROOT/agent/pfh_agent" ] || die "Hãy chạy script từ bản checkout của repo (không tìm thấy server/ và agent/ tại $ROOT)."

# ---- Homebrew (never run brew as root) ----
BREW=""
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && { BREW=$b; break; }; done
brew_user() { sudo -u "$RUN_USER" -H "$BREW" "$@"; }

# ---- Python >= 3.10 ----
PY=""
for c in /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3.10 \
         /usr/local/bin/python3.13 /usr/local/bin/python3.12 /usr/local/bin/python3.11 /usr/local/bin/python3.10 \
         /Library/Frameworks/Python.framework/Versions/3.13/bin/python3 /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \
         /Library/Frameworks/Python.framework/Versions/3.11/bin/python3 /usr/local/bin/python3 /opt/homebrew/bin/python3 /usr/bin/python3; do
  [ -x "$c" ] || continue
  if "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null \
     && "$c" -c 'import venv, ensurepip' 2>/dev/null; then PY=$c; break; fi
done
[ -n "$PY" ] || die "Cần Python >= 3.10. Cài: brew install python@3.12 (hoặc tải từ python.org) rồi chạy lại."
log "Dùng Python: $PY ($("$PY" -V 2>&1))"

# ---- LibreOffice (optional) ----
SOFFICE=/Applications/LibreOffice.app/Contents/MacOS/soffice
if [ ! -x "$SOFFICE" ] && ! have soffice; then
  if [ "$WITH_OFFICE" -eq 1 ] && [ -n "$BREW" ]; then
    log "Cài LibreOffice bằng Homebrew"
    brew_user install --cask libreoffice || warn "Cài LibreOffice thất bại."
  else
    warn "Chưa có LibreOffice: không chuyển được Word/Excel/PowerPoint. Cài bằng 'brew install --cask libreoffice' hoặc chạy lại với --with-office (cần Homebrew)."
  fi
fi

# ---- build web / agent package as the normal user ----
if [ ! -f "$ROOT/web/dist/index.html" ]; then
  have npm || die "Thiếu web/dist và chưa có Node.js. Cài: brew install node (>= 18) rồi chạy lại, hoặc build web trên máy khác (scripts/build-dist.sh)."
  log "Build web"
  # no install scripts, run unprivileged
  sudo -u "$RUN_USER" -H sh -c "cd '$ROOT/web' && npm ci --ignore-scripts && npm run build"
fi
[ -f "$ROOT/web/dist/index.html" ] || die "web/dist/index.html không tồn tại sau khi build."
if [ ! -f "$ROOT/dist/agent/pfh_agent.tar.gz" ]; then
  sudo -u "$RUN_USER" -H sh "$ROOT/scripts/build-dist.sh" --skip-web
fi

# ---- copy app ----
log "Sao chép ứng dụng vào $APP"
unload_daemon
no_symlink "$APP" "$CONF_DIR" "$ENV_FILE" "$DATA" "$LOG"
ensure_service_account
mkdir -p "$APP/web" "$APP/dist" "$CONF_DIR" "$DATA" "$(dirname "$LOG")"
rm -rf "$APP/server" "$APP/agent" "$APP/web/dist" "$APP/dist/agent"
copy_tree() {
  mkdir -p "$2"
  (cd "$1" && tar -cf - --exclude=tests --exclude=__pycache__ --exclude=.pytest_cache --exclude='*.pyc' \
      --exclude='*.egg-info' --exclude=node_modules .) | (cd "$2" && tar -xf -)
}
copy_tree "$ROOT/server" "$APP/server"
copy_tree "$ROOT/agent" "$APP/agent"
copy_tree "$ROOT/web/dist" "$APP/web/dist"
copy_tree "$ROOT/dist/agent" "$APP/dist/agent"
chown -R root:wheel "$APP"
chmod -R go-w "$APP"

log "Tạo venv và cài thư viện Python"
[ -x "$APP/venv/bin/python" ] || "$PY" -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet --no-cache-dir --upgrade pip
"$APP/venv/bin/pip" install --quiet --no-cache-dir --upgrade -r "$APP/server/requirements.txt"
"$APP/venv/bin/pip" install --quiet --no-cache-dir --upgrade "$APP/agent"
"$APP/venv/bin/pip" install --quiet --no-cache-dir --force-reinstall --no-deps "$APP/agent"
rm -rf "$APP/agent/build" "$APP/agent"/*.egg-info

# ---- env file (idempotent) ----
[ -f "$ENV_FILE" ] || { umask 077; : > "$ENV_FILE"; umask 022; }
get_env() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
set_env() {
  tmp=$(mktemp "$CONF_DIR/.env.XXXXXX")
  grep -v "^$1=" "$ENV_FILE" > "$tmp" || true
  printf '%s=%s\n' "$1" "$2" >> "$tmp"
  cat "$tmp" > "$ENV_FILE"; rm -f "$tmp"
}
default_env() { [ -n "$(get_env "$1")" ] || set_env "$1" "$2"; }
rand() { "$APP/venv/bin/python" -c "import secrets,sys; print(secrets.$1)"; }

NEW_PASSWORD=""
if [ -z "$(get_env APP_PASSWORD)" ]; then
  NEW_PASSWORD=$(rand 'token_urlsafe(18)')
  set_env APP_PASSWORD "$NEW_PASSWORD"
fi
default_env SECRET_KEY "$(rand 'token_hex(32)')"
default_env HOST 127.0.0.1
default_env PORT 8080
default_env LOCAL_AGENT_MODE spawn
default_env ENABLE_LOCAL_AGENT true
default_env ADMIN_PORT 8081
default_env TAILNET_BIND auto
default_env DATA_DIR "$DATA"
default_env PFH_AUTO_SETUP false
[ -z "$LISTEN" ] || set_env HOST "$LISTEN"
[ -z "$PORT" ] || set_env PORT "$PORT"
[ -z "$PUBLIC_URL" ] || set_env PUBLIC_URL "$PUBLIC_URL"
no_symlink "$ENV_FILE"
chown -h root:"$SVC_GROUP" "$ENV_FILE"
chmod 640 "$ENV_FILE"
chown -h root:wheel "$CONF_DIR"; chmod 755 "$CONF_DIR"
HOST_V=$(get_env HOST); PORT_V=$(get_env PORT)
chown -hR "$SVC_USER:$SVC_GROUP" "$DATA"
chmod 700 "$DATA"
no_symlink "$LOG"
( umask 027; touch "$LOG" )
chown -h "$SVC_USER:$SVC_GROUP" "$LOG"; chmod 640 "$LOG"

# ---- LaunchDaemon ----
log "Tạo LaunchDaemon $LABEL"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>UserName</key><string>$SVC_USER</string>
  <key>GroupName</key><string>$SVC_GROUP</string>
  <key>ProgramArguments</key><array>
    <string>$APP/venv/bin/python</string><string>-m</string><string>app</string>
  </array>
  <key>WorkingDirectory</key><string>$APP/server</string>
  <key>EnvironmentVariables</key><dict>
    <key>PFH_ENV_FILE</key><string>$ENV_FILE</string>
    <key>HOME</key><string>$DATA</string>
    <key>PYTHONUNBUFFERED</key><string>1</string>
    <key>PYTHONDONTWRITEBYTECODE</key><string>1</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardOutPath</key><string>$LOG</string>
  <key>StandardErrorPath</key><string>$LOG</string>
</dict></plist>
PLISTEOF
chown root:wheel "$PLIST"
chmod 644 "$PLIST"
plutil -lint "$PLIST" >/dev/null || die "plist không hợp lệ"
launchctl bootstrap system "$PLIST" 2>/dev/null || launchctl load -w "$PLIST"

# ---- self-check ----
log "Chờ hub khởi động (http://127.0.0.1:$PORT_V/healthz)"
ok=0; i=0
while [ "$i" -lt 40 ]; do
  if "$APP/venv/bin/python" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:$PORT_V/healthz', timeout=2)" 2>/dev/null; then ok=1; break; fi
  i=$((i+1)); sleep 1
done
if [ "$ok" -eq 1 ]; then log "Hub đang chạy."; else
  warn "Hub chưa phản hồi /healthz. Xem log: tail -n 50 $LOG"
  tail -n 20 "$LOG" 2>/dev/null || true
fi

echo
echo "--- USB Brother ---"
system_profiler SPUSBDataType 2>/dev/null | grep -i -B3 -A8 'brother\|0x04f9' || echo "(không thấy thiết bị Brother nào - kiểm tra cáp USB/nguồn máy in)"
echo "--- Máy in CUPS (lpstat -v) ---"
lpstat -v 2>&1 || echo "(chưa có máy in)"
echo "Ghi chú: macOS thường tự thêm máy Brother USB (AirPrint/IPP-USB). Nếu model không hỗ trợ driverless, cài driver macOS của Brother (support.brother.com) rồi thêm máy in trong System Settings > Printers & Scanners."

if [ "$HOST_V" = "0.0.0.0" ]; then
  ADDR=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || echo "<ip-may-nay>")
else ADDR=127.0.0.1; fi
URL=$(get_env PUBLIC_URL); [ -n "$URL" ] || URL="http://$ADDR:$PORT_V"
echo
echo "================================================"
echo " Print Far Home đã sẵn sàng: $URL"
if [ -n "$NEW_PASSWORD" ]; then
  echo " Mật khẩu đăng nhập (chỉ hiện một lần): $NEW_PASSWORD"
else
  echo " Mật khẩu: giữ nguyên như lần cài trước (xem APP_PASSWORD trong $ENV_FILE)"
fi
echo " Quản trị: http://127.0.0.1:$(get_env ADMIN_PORT)  (chỉ trên máy này; hoặc qua Tailscale: http://<ip-tailscale>:$PORT_V)"
echo " Mẹo: vào Cài đặt > Mật khẩu chia sẻ để đặt mật khẩu cho người khác vào trang tải file/in."
echo " Cấu hình: $ENV_FILE   Log: $LOG"
echo "================================================"
exit 0
