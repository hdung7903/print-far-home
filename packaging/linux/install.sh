#!/bin/sh
# Print Far Home - native all-in-one installer (hub + built-in agent) for Ubuntu/Debian (Fedora best-effort).
# Run as root from a repo checkout:   sudo sh packaging/linux/install.sh [options]
#   --listen 127.0.0.1|0.0.0.0   address the hub binds to (default 127.0.0.1; kept on rerun)
#   --port N                     TCP port (default 8080)
#   --public-url URL             public https URL (sets PUBLIC_URL)
#   --no-office                  skip LibreOffice (no Word/Excel/PowerPoint conversion)
#   --no-service                 no systemd (WSL/containers): start cupsd + hub in the background now,
#                                print the command to start it again after reboot
#   --uninstall [--purge]        remove service + /opt/pfh (keeps config/data unless --purge)
set -eu

APP=/opt/pfh
CONF_DIR=/etc/pfh
ENV_FILE=$CONF_DIR/pfh.env
DATA=/var/lib/pfh
UNIT=/etc/systemd/system/pfh.service
SVC_USER=pfh

LISTEN=""; PORT=""; PUBLIC_URL=""; OFFICE=1; UNINSTALL=0; PURGE=0; NO_SERVICE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --listen) LISTEN=${2:?--listen cần giá trị}; shift 2 ;;
    --port) PORT=${2:?--port cần giá trị}; shift 2 ;;
    --public-url) PUBLIC_URL=${2:?--public-url cần giá trị}; shift 2 ;;
    --no-office) OFFICE=0; shift ;;
    --no-service) NO_SERVICE=1; shift ;;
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

[ "$(id -u)" -eq 0 ] || die "Hãy chạy bằng root (sudo)."
[ "$NO_SERVICE" -eq 1 ] || have systemctl || die "Cần systemd (systemctl). Trên WSL/container hãy thêm --no-service."

if [ "$UNINSTALL" -eq 1 ]; then
  log "Gỡ Print Far Home"
  systemctl disable --now pfh.service 2>/dev/null || true
  rm -f "$UNIT"
  systemctl daemon-reload || true
  rm -rf "$APP"
  if [ "$PURGE" -eq 1 ]; then
    rm -rf "$DATA" "$CONF_DIR"
    userdel "$SVC_USER" 2>/dev/null || true
    log "Đã xoá cả cấu hình ($CONF_DIR), dữ liệu ($DATA) và user $SVC_USER."
  else
    log "Giữ lại cấu hình $CONF_DIR và dữ liệu $DATA (thêm --purge để xoá)."
  fi
  exit 0
fi

# ---- validate flags ----
case "$LISTEN" in ""|127.0.0.1|0.0.0.0) ;; *) die "--listen chỉ nhận 127.0.0.1 hoặc 0.0.0.0" ;; esac
case "$PORT" in
  "") ;;
  *[!0-9]*) die "--port phải là số" ;;
  *) [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "--port ngoài khoảng 1-65535" ;;
esac
case "$PUBLIC_URL" in ""|http://*|https://*) ;; *) die "--public-url phải bắt đầu bằng http:// hoặc https://" ;; esac

ROOT=$(cd "$(dirname "$0")/../.." && pwd)
[ -d "$ROOT/server/app" ] && [ -d "$ROOT/agent/pfh_agent" ] || die "Hãy chạy script từ bản checkout của repo (không tìm thấy server/ và agent/ tại $ROOT)."

# ---- distro detection ----
ID=""; ID_LIKE=""
if [ -r /etc/os-release ]; then
  # shellcheck disable=SC1091
  . /etc/os-release
fi
PM=""
if have apt-get; then PM=apt
elif have dnf; then PM=dnf
fi
log "Hệ điều hành: ${PRETTY_NAME:-${ID:-unknown}} (trình quản lý gói: ${PM:-không rõ})"

need_node=0
[ -f "$ROOT/web/dist/index.html" ] || need_node=1

apt_try() { apt-get install -y --no-install-recommends "$@" >/dev/null 2>&1 || warn "Bỏ qua gói tuỳ chọn: $*"; }

case "$PM" in
  apt)
    export DEBIAN_FRONTEND=noninteractive
    log "Cài gói bằng apt"
    apt-get update -y
    apt-get install -y --no-install-recommends \
      cups cups-client cups-filters ghostscript poppler-utils \
      printer-driver-brlaser printer-driver-gutenprint \
      foomatic-db-compressed-ppds openprinting-ppds \
      usbutils python3 python3-venv python3-pip ca-certificates curl \
      fonts-noto-core fonts-liberation fonts-dejavu-core
    apt_try printer-driver-ptouch
    apt_try ipp-usb
    if [ "$OFFICE" -eq 1 ]; then
      log "Cài LibreOffice (có thể mất vài phút)"
      apt-get install -y --no-install-recommends libreoffice-writer-nogui libreoffice-calc-nogui libreoffice-impress-nogui \
        || apt-get install -y --no-install-recommends libreoffice-writer libreoffice-calc libreoffice-impress \
        || warn "Không cài được LibreOffice; chỉ in được PDF/ảnh/văn bản."
    fi
    if [ "$need_node" -eq 1 ]; then
      apt-get install -y --no-install-recommends nodejs npm || warn "Không cài được nodejs/npm"
    fi
    ;;
  dnf)
    log "Cài gói bằng dnf (best-effort)"
    dnf install -y cups cups-filters ghostscript poppler-utils usbutils python3 python3-pip curl ca-certificates \
      liberation-fonts dejavu-sans-fonts google-noto-sans-fonts gutenprint-cups
    dnf install -y brlaser || warn "Gói brlaser không có sẵn trong repo (thử COPR/RPM Fusion)."
    dnf install -y ptouch-driver || dnf install -y printer-driver-ptouch || true
    dnf install -y ipp-usb || true
    if [ "$OFFICE" -eq 1 ]; then
      dnf install -y libreoffice-writer libreoffice-calc libreoffice-impress || warn "Không cài được LibreOffice."
    fi
    if [ "$need_node" -eq 1 ]; then dnf install -y nodejs npm || warn "Không cài được nodejs/npm"; fi
    ;;
  *)
    warn "Không nhận ra trình quản lý gói. Hãy tự cài: cups, cups-filters, brlaser, python3 (>=3.10) + venv, libreoffice, usbutils."
    ;;
esac

# ---- python check ----
have python3 || die "Thiếu python3."
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Cần Python >= 3.10 (hiện có $(python3 -V 2>&1)). Dùng Ubuntu 22.04+/Debian 12+ hoặc cài Python mới hơn."
python3 -c 'import venv, ensurepip' 2>/dev/null || die "Thiếu python3-venv."

# ---- web build if needed ----
if [ "$need_node" -eq 1 ]; then
  have npm && have node || die "Thiếu web/dist và không có Node.js. Cài Node >= 18 (https://github.com/nodesource/distributions) hoặc chạy scripts/build-dist.sh trên máy khác rồi copy web/dist sang."
  node_major=$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)
  if [ "$node_major" -lt 18 ]; then
    die "Node.js $(node -v) quá cũ (cần >= 18). Cài bản mới: https://github.com/nodesource/distributions rồi chạy lại; hoặc build web trên máy khác (scripts/build-dist.sh) và copy thư mục web/dist."
  fi
  # Never run npm install scripts as root: --ignore-scripts, and drop to the invoking user when known.
  log "Build web (npm ci --ignore-scripts && npm run build)"
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ] && have runuser; then
    runuser -u "$SUDO_USER" -- sh -c "cd '$ROOT/web' && npm ci --ignore-scripts && npm run build" \
      || die "Build web thất bại (chạy bằng $SUDO_USER). Kiểm tra quyền ghi trên $ROOT/web hoặc build trước bằng scripts/build-dist.sh."
  else
    (cd "$ROOT/web" && npm ci --ignore-scripts && npm run build)
  fi
fi
[ -f "$ROOT/web/dist/index.html" ] || die "web/dist/index.html không tồn tại sau khi build."
if [ ! -f "$ROOT/dist/agent/pfh_agent.tar.gz" ]; then
  log "Đóng gói agent (dist/agent)"
  sh "$ROOT/scripts/build-dist.sh" --skip-web
fi

# ---- CUPS ----
if [ "$NO_SERVICE" -eq 1 ]; then
  if ! lpstat -r 2>/dev/null | grep -q "scheduler is running"; then
    log "Khởi động cupsd (không có systemd)"
    mkdir -p /run/cups && /usr/sbin/cupsd || warn "Không khởi động được cupsd"
    sleep 2
  fi
else
  systemctl enable --now cups 2>/dev/null || systemctl enable --now cups.socket 2>/dev/null || warn "Không bật được dịch vụ cups"
  systemctl enable --now ipp-usb 2>/dev/null || true
fi

# Unprivileged service user in a CUPS SystemGroup (lpadmin > lp > sys). Never root/wheel/sudo.
ADMIN_GROUP=""
SYSGROUPS=$(sed -n 's/^[[:space:]]*SystemGroup[[:space:]]\{1,\}//p' /etc/cups/cups-files.conf 2>/dev/null || true)
[ -n "$SYSGROUPS" ] || SYSGROUPS="lpadmin sys"
for want in lpadmin lp sys; do
  for g in $SYSGROUPS; do
    if [ "$g" = "$want" ] && getent group "$g" >/dev/null 2>&1; then ADMIN_GROUP=$g; break 2; fi
  done
done
[ -n "$ADMIN_GROUP" ] || die "Không tìm thấy nhóm quản trị CUPS (SystemGroup trong /etc/cups/cups-files.conf). Từ chối chạy hub bằng root."

if ! getent passwd "$SVC_USER" >/dev/null 2>&1; then
  NOLOGIN=/usr/sbin/nologin; [ -x "$NOLOGIN" ] || NOLOGIN=/sbin/nologin
  useradd --system --no-create-home --home-dir "$DATA" --shell "$NOLOGIN" "$SVC_USER" \
    || useradd -r -M -d "$DATA" -s "$NOLOGIN" "$SVC_USER"
fi
usermod -a -G "$ADMIN_GROUP" "$SVC_USER"
if [ "$ADMIN_GROUP" != lp ] && getent group lp >/dev/null 2>&1; then usermod -a -G lp "$SVC_USER"; fi
log "User $SVC_USER thuộc nhóm CUPS $ADMIN_GROUP"

# ---- copy app ----
log "Sao chép ứng dụng vào $APP"
[ "$NO_SERVICE" -eq 1 ] || systemctl stop pfh.service 2>/dev/null || true
mkdir -p "$APP/web" "$APP/dist"
rm -rf "$APP/server" "$APP/agent" "$APP/web/dist" "$APP/dist/agent"
copy_tree() { # src dst
  mkdir -p "$2"
  (cd "$1" && tar -cf - --exclude=tests --exclude=__pycache__ --exclude=.pytest_cache --exclude='*.pyc' \
      --exclude='*.egg-info' --exclude=node_modules .) | (cd "$2" && tar -xf -)
}
copy_tree "$ROOT/server" "$APP/server"
copy_tree "$ROOT/agent" "$APP/agent"
copy_tree "$ROOT/web/dist" "$APP/web/dist"
copy_tree "$ROOT/dist/agent" "$APP/dist/agent"
chown -R root:root "$APP"
chmod -R go-w "$APP"

log "Tạo venv và cài thư viện Python"
[ -x "$APP/venv/bin/python" ] || python3 -m venv "$APP/venv"
"$APP/venv/bin/pip" install --quiet --upgrade pip
"$APP/venv/bin/pip" install --quiet --upgrade -r "$APP/server/requirements.txt"
"$APP/venv/bin/pip" install --quiet --upgrade "$APP/agent"
"$APP/venv/bin/pip" install --quiet --force-reinstall --no-deps "$APP/agent"
rm -rf "$APP/agent/build" "$APP/agent"/*.egg-info
have restorecon && restorecon -R "$APP" 2>/dev/null || true

# ---- env file (idempotent: keep existing values) ----
mkdir -p "$CONF_DIR"
chmod 755 "$CONF_DIR"
[ -f "$ENV_FILE" ] || { umask 077; : > "$ENV_FILE"; umask 022; }
get_env() { sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; }
set_env() { # KEY VALUE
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
[ -z "$LISTEN" ] || set_env HOST "$LISTEN"
[ -z "$PORT" ] || set_env PORT "$PORT"
[ -z "$PUBLIC_URL" ] || set_env PUBLIC_URL "$PUBLIC_URL"
chown root:"$SVC_USER" "$ENV_FILE"
chmod 640 "$ENV_FILE"
HOST_V=$(get_env HOST); PORT_V=$(get_env PORT)

RUN_CMD="cd $APP/server && PFH_ENV_FILE=$ENV_FILE HOME=$DATA $APP/venv/bin/python -m app"
if [ "$NO_SERVICE" -eq 1 ]; then
  log "Không dùng systemd: chạy hub nền bằng user $SVC_USER (log: /var/log/pfh.log)"
  touch /var/log/pfh.log && chown "$SVC_USER" /var/log/pfh.log
  mkdir -p "$DATA" && chown "$SVC_USER:$SVC_USER" "$DATA"
  runuser -u "$SVC_USER" -- sh -c "$RUN_CMD >>/var/log/pfh.log 2>&1 &"
else
# ---- systemd unit ----
log "Tạo dịch vụ systemd pfh"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=Print Far Home hub (with built-in agent)
After=network-online.target cups.service
Wants=network-online.target

[Service]
User=$SVC_USER
WorkingDirectory=$APP/server
Environment=PFH_ENV_FILE=$ENV_FILE
Environment=HOME=$DATA
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=$APP/venv/bin/python -m app
StateDirectory=pfh
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=full
ProtectHome=true
PrivateTmp=true
ProtectKernelModules=true
ProtectControlGroups=true
RestrictSUIDSGID=true

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl daemon-reload
systemctl enable pfh.service >/dev/null 2>&1
systemctl restart pfh.service
fi

# ---- self-check ----
log "Chờ hub khởi động (http://127.0.0.1:$PORT_V/healthz)"
ok=0
i=0
while [ "$i" -lt 40 ]; do
  if "$APP/venv/bin/python" -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:$PORT_V/healthz', timeout=2)" 2>/dev/null; then ok=1; break; fi
  i=$((i+1)); sleep 1
done
if [ "$ok" -eq 1 ]; then log "Hub đang chạy."; else
  warn "Hub chưa phản hồi /healthz. Xem log: journalctl -u pfh -n 50 --no-pager"
  journalctl -u pfh -n 20 --no-pager 2>/dev/null || tail -n 20 /var/log/pfh.log 2>/dev/null || true
fi

echo
echo "--- Máy in USB Brother (lsusb -d 04f9:) ---"
if have lsusb; then lsusb -d 04f9: || echo "(không thấy thiết bị Brother nào - kiểm tra cáp USB/nguồn máy in)"; fi
echo "--- Hàng đợi CUPS (lpstat -v) ---"
lpstat -v 2>&1 || echo "(chưa có máy in; agent sẽ tự tạo hàng đợi sau vài giây khi thấy máy Brother)"

if [ "$HOST_V" = "0.0.0.0" ]; then
  ADDR=$(hostname -I 2>/dev/null | cut -d' ' -f1); ADDR=${ADDR:-<ip-may-nay>}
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
if [ "$NO_SERVICE" -eq 1 ]; then
  echo " Cấu hình: $ENV_FILE   Log: /var/log/pfh.log"
  echo " Sau khi khởi động lại máy, chạy: sudo runuser -u $SVC_USER -- sh -c '$RUN_CMD &'"
else
  echo " Cấu hình: $ENV_FILE   Log: journalctl -u pfh -f"
fi
echo "================================================"
[ "$HOST_V" = "127.0.0.1" ] && echo "Hub chỉ nghe localhost. Truy cập từ xa: dùng Cloudflare Tunnel/Tailscale (xem packaging/README.md)."
exit 0
