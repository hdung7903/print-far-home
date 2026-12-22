#!/bin/sh
# Print Far Home agent installer (Linux as root / macOS as user).
# Usage: PFH_SERVER=https://print.example.com PFH_TOKEN=xxxx PFH_SHA256=<hash> sh install.sh
# PFH_TOKEN có thể để trống: installer sẽ chạy `pfh-agent pair` (ghép nối bằng mã) trước khi bật dịch vụ.
set -eu

: "${PFH_SERVER:?Thiếu PFH_SERVER}"
PFH_TOKEN=${PFH_TOKEN:-}
PFH_SERVER=${PFH_SERVER%/}
PKG_URL="$PFH_SERVER/agent/pfh_agent.tar.gz"

log() { printf '==> %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

# http:// chỉ được phép khi đường truyền đã xác thực: loopback, Tailscale (100.64/10, fd7a:115c:a1e0::/48, *.ts.net).
# Nơi khác (LAN thường) cần PFH_ALLOW_HTTP=1.
http_trusted() {
  hp=${1#http://}; hp=${hp%%/*}; hp=${hp##*@}
  case "$hp" in
    \[*) h=${hp%%]*}; h=${h#\[} ;;
    *) h=${hp%%:*} ;;
  esac
  h=$(printf '%s' "$h" | tr 'A-Z' 'a-z'); h=${h%.}
  case "$h" in
    localhost|*.localhost|*.ts.net|::1|127.*) return 0 ;;
    fd7a:115c:a1e0:*) return 0 ;;
    100.*)
      o2=${h#100.}; o2=${o2%%.*}
      case "$o2" in ''|*[!0-9]*) return 1 ;; esac
      [ "$o2" -ge 64 ] && [ "$o2" -le 127 ] && return 0 ;;
  esac
  return 1
}
case "$PFH_SERVER" in
  https://*) ;;
  http://*)
    if [ "${PFH_ALLOW_HTTP:-}" != "1" ] && ! http_trusted "$PFH_SERVER"; then
      echo "PFH_SERVER dùng http:// qua mạng không được xác thực. Hãy dùng https://, địa chỉ Tailscale (100.x / *.ts.net) hoặc localhost;"
      echo "nếu chỉ dùng trong LAN tin cậy, đặt PFH_ALLOW_HTTP=1."
      exit 1
    fi ;;
  *) echo "PFH_SERVER phải bắt đầu bằng https:// (hoặc http:// trên Tailscale/localhost)"; exit 1 ;;
esac
ALLOW_HTTP_LINE=""
[ "${PFH_ALLOW_HTTP:-}" = "1" ] && ALLOW_HTTP_LINE="PFH_ALLOW_HTTP=1"

# Download the agent package once and verify its sha256 before installing anything.
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/pfh_agent.tar.gz"
fetch_pkg() {
  if have curl; then curl -fsSL -o "$PKG" "$PKG_URL"; else wget -qO "$PKG" "$PKG_URL"; fi
  if [ -n "${PFH_SHA256:-}" ]; then
    if have sha256sum; then got=$(sha256sum "$PKG" | cut -d' ' -f1); else got=$(shasum -a 256 "$PKG" | cut -d' ' -f1); fi
    [ "$got" = "$PFH_SHA256" ] || { echo "SHA-256 của gói agent không khớp (có thể bị giả mạo): $got"; exit 1; }
    log "Đã kiểm tra SHA-256 gói agent"
  elif [ "${PFH_ALLOW_UNVERIFIED:-}" != "1" ]; then
    echo "Thiếu PFH_SHA256 — hãy copy lại lệnh cài từ giao diện web (hoặc đặt PFH_ALLOW_UNVERIFIED=1)."; exit 1
  fi
}
fetch_pkg

if [ "$(uname -s)" = "Darwin" ]; then
  have python3 || { echo "Cần python3 (xcode-select --install hoặc brew install python)"; exit 1; }
  DIR="$HOME/.pfh-agent"
  PLIST="$HOME/Library/LaunchAgents/vn.printfarhome.agent.plist"
  # Chạy lại không kèm token: giữ token cũ trong plist.
  if [ -z "$PFH_TOKEN" ] && [ -r "$PLIST" ]; then
    PFH_TOKEN=$(/usr/libexec/PlistBuddy -c "Print :EnvironmentVariables:PFH_TOKEN" "$PLIST" 2>/dev/null || true)
  fi
  log "Tạo venv tại $DIR"
  python3 -m venv "$DIR/venv"
  "$DIR/venv/bin/pip" install --quiet --upgrade pip
  "$DIR/venv/bin/pip" install --quiet --upgrade "$PKG"
  mkdir -p "$HOME/Library/LaunchAgents"
  STATE_DIR="$HOME/.local/state/pfh-agent"  # the agent's default state dir (the plist sets no XDG_STATE_HOME)
  mkdir -p "$STATE_DIR"
  launchctl unload "$PLIST" 2>/dev/null || true
  umask 077
  cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>vn.printfarhome.agent</string>
  <key>ProgramArguments</key><array><string>$DIR/venv/bin/pfh-agent</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>PFH_SERVER</key><string>$PFH_SERVER</string>
    <key>PFH_TOKEN</key><string>$PFH_TOKEN</string>
    <key>PFH_AUTO_SETUP</key><string>false</string>
$([ -n "$ALLOW_HTTP_LINE" ] && echo "    <key>PFH_ALLOW_HTTP</key><string>1</string>")
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>5</integer>
  <key>StandardErrorPath</key><string>$STATE_DIR/agent-console.log</string>
  <key>StandardOutPath</key><string>$STATE_DIR/agent-console.log</string>
</dict></plist>
PLISTEOF
  chmod 600 "$PLIST"
  umask 022
  if [ -z "$PFH_TOKEN" ]; then
    log "Chưa có token: ghép nối bằng mã"
    if ! "$DIR/venv/bin/pfh-agent" pair --server "$PFH_SERVER" --no-service; then
      echo "Ghép nối chưa thành công; dịch vụ CHƯA được bật."
      echo "Chạy lại: $DIR/venv/bin/pfh-agent pair   rồi: launchctl load $PLIST"
      exit 1
    fi
  fi
  launchctl load "$PLIST"
  log "Xong. Log: $STATE_DIR/agent.log (macOS: hãy thêm máy in Brother trong System Settings > Printers)"
  exit 0
fi

[ "$(id -u)" -eq 0 ] || { echo "Hãy chạy bằng root (sudo)."; exit 1; }

if have apt-get; then
  log "Cài gói bằng apt"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y cups printer-driver-brlaser printer-driver-ptouch python3 python3-venv python3-pip usbutils
  apt-get install -y sane-utils || echo "(Bỏ qua: sane-utils không cài được, sẽ không quét được)"
elif have dnf; then
  log "Cài gói bằng dnf"
  dnf install -y cups python3 python3-pip usbutils
  dnf install -y sane-backends || echo "(Bỏ qua: sane-backends không cài được, sẽ không quét được)"
  dnf install -y brlaser || echo "(Bỏ qua: gói brlaser không có sẵn)"
elif have pacman; then
  log "Cài gói bằng pacman (best-effort)"
  pacman -Sy --noconfirm --needed cups python python-pip usbutils
  echo "(Arch: cài brlaser từ AUR nếu cần)"
else
  echo "Không nhận ra trình quản lý gói; hãy tự cài cups, brlaser, python3-venv."
fi

if have systemctl; then
  systemctl enable --now cups 2>/dev/null || systemctl enable --now cups.socket 2>/dev/null || true
fi

# Root only ever runs code from a tree that root itself just built: on a re-install the old tree (which may belong to the
# service user, see below) is thrown away instead of being upgraded in place by root.
if have systemctl; then systemctl stop pfh-agent 2>/dev/null || true; fi
rm -rf /opt/pfh-agent
log "Tạo venv /opt/pfh-agent"
python3 -m venv /opt/pfh-agent
/opt/pfh-agent/bin/pip install --quiet --upgrade pip
/opt/pfh-agent/bin/pip install --quiet --upgrade "$PKG"

# Self-update opt-out chosen at install time (PFH_NO_AUTO_UPDATE=1, or kept from an earlier install): the agent then
# never writes to its own code, so the tree stays root-owned.
NO_AUTO_UPDATE=""
if [ "${PFH_NO_AUTO_UPDATE:-}" = "1" ] || { [ -r /etc/pfh-agent.env ] && grep -qx 'PFH_NO_AUTO_UPDATE=1' /etc/pfh-agent.env; }; then
  NO_AUTO_UPDATE=1
fi

# Run the agent as an unprivileged user that belongs to a CUPS admin group listed in SystemGroup
# (cups-files.conf). Preference: lpadmin, then lp, then sys. Never wheel/root/adm/sudo (too broad).
RUN_USER=root
ADMIN_GROUP=""
SYSGROUPS=$(sed -n 's/^[[:space:]]*SystemGroup[[:space:]]\{1,\}//p' /etc/cups/cups-files.conf 2>/dev/null || true)
[ -n "$SYSGROUPS" ] || SYSGROUPS="lpadmin sys"  # CUPS default when unset is "sys root" (Debian: lpadmin)
for want in lpadmin lp sys; do
  for g in $SYSGROUPS; do
    if [ "$g" = "$want" ] && getent group "$g" >/dev/null 2>&1; then ADMIN_GROUP=$g; break 2; fi
  done
done
if [ -n "$ADMIN_GROUP" ]; then
  getent passwd pfh-agent >/dev/null 2>&1 || \
    useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin pfh-agent 2>/dev/null || \
    useradd -r -M -d /nonexistent -s /sbin/nologin pfh-agent
  usermod -a -G "$ADMIN_GROUP" pfh-agent
  RUN_USER=pfh-agent
  # Tự cập nhật: agent pip-install vào chính venv này nên user dịch vụ phải ghi được vào đó. Vì vậy root KHÔNG BAO GIỜ
  # chạy mã trong cây này (xem wrapper /usr/local/bin/pfh-agent bên dưới). Tắt tự cập nhật thì cây giữ nguyên của root.
  if [ -z "$NO_AUTO_UPDATE" ]; then
    chown -R pfh-agent /opt/pfh-agent
    log "Agent chạy bằng user pfh-agent (nhóm $ADMIN_GROUP); /opt/pfh-agent thuộc pfh-agent để tự cập nhật"
  else
    log "Agent chạy bằng user pfh-agent (nhóm $ADMIN_GROUP); tự cập nhật đã tắt nên /opt/pfh-agent giữ quyền root"
  fi
else
  log "CẢNH BÁO: không tìm thấy nhóm quản trị CUPS, agent sẽ chạy bằng root"
fi

# On rerun keep the operator's earlier choices for these two settings (and the token, if none given).
ONLY_BROTHER=true
AUTO_SETUP=true
if [ -r /etc/pfh-agent.env ]; then
  v=$(sed -n 's/^PFH_ONLY_BROTHER=//p' /etc/pfh-agent.env | tail -n 1)
  [ -n "$v" ] && ONLY_BROTHER=$v
  v=$(sed -n 's/^PFH_AUTO_SETUP=//p' /etc/pfh-agent.env | tail -n 1)
  [ -n "$v" ] && AUTO_SETUP=$v
  if [ -z "$ALLOW_HTTP_LINE" ] && grep -qx 'PFH_ALLOW_HTTP=1' /etc/pfh-agent.env; then ALLOW_HTTP_LINE="PFH_ALLOW_HTTP=1"; fi
  if [ -z "$PFH_TOKEN" ]; then
    PFH_TOKEN=$(sed -n 's/^PFH_TOKEN=//p' /etc/pfh-agent.env | tail -n 1)
  fi
fi

log "Ghi /etc/pfh-agent.env"
umask 077
cat > /etc/pfh-agent.env <<ENVEOF
PFH_SERVER=$PFH_SERVER
PFH_TOKEN=$PFH_TOKEN
PFH_ONLY_BROTHER=$ONLY_BROTHER
PFH_AUTO_SETUP=$AUTO_SETUP
ENVEOF
[ -z "$ALLOW_HTTP_LINE" ] || echo "$ALLOW_HTTP_LINE" >> /etc/pfh-agent.env
[ -z "$NO_AUTO_UPDATE" ] || echo "PFH_NO_AUTO_UPDATE=1" >> /etc/pfh-agent.env
chmod 600 /etc/pfh-agent.env
umask 022

log "Tạo dịch vụ systemd pfh-agent"
cat > /etc/systemd/system/pfh-agent.service <<UNITEOF
[Unit]
Description=Print Far Home agent
After=network-online.target cups.service
Wants=network-online.target
# no start-rate limit: a crashing new version must keep being restarted so bootstrap can roll it back (3 attempts)
StartLimitIntervalSec=0

[Service]
EnvironmentFile=/etc/pfh-agent.env
ExecStart=/opt/pfh-agent/bin/pfh-agent
User=$RUN_USER
NoNewPrivileges=true
StateDirectory=pfh-agent
ProtectSystem=full
ProtectHome=true
PrivateTmp=true
# Restart=always: agent thoát mã 75 sau khi tự cập nhật và được systemd bật lại
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
UNITEOF

# /usr/local/bin/pfh-agent: a small ROOT-OWNED launcher, not a symlink into the venv. When the venv belongs to the service
# user, running it as root (sudo pfh-agent pair) would execute code that user can rewrite; the launcher drops to the
# service user instead and does the root-only parts (writing /etc/pfh-agent.env, restarting the service) itself.
mkdir -p /usr/local/bin
rm -f /usr/local/bin/pfh-agent
cat > /usr/local/bin/pfh-agent <<'WRAPEOF'
#!/bin/sh
# Print Far Home launcher (written by install.sh, root-owned). Root never executes service-user-writable code.
DIR=/opt/pfh-agent
BIN=$DIR/bin/pfh-agent
SVC=pfh-agent
ENVF=/etc/pfh-agent.env
if [ "$(id -u)" -ne 0 ]; then exec "$BIN" "$@"; fi

# Is every file in the tree root-owned and not group/other-writable (symlinks: owner only)?
unsafe=0
if [ -L "$DIR" ] || [ -L "$DIR/bin" ]; then
  unsafe=1
elif [ -n "$(find "$DIR" \( ! -user root -o \( ! -type l \( -perm -0020 -o -perm -0002 \) \) \) -print -quit 2>/dev/null)" ]; then
  unsafe=1
fi
if [ "$unsafe" = 0 ]; then exec "$BIN" "$@"; fi

id "$SVC" >/dev/null 2>&1 || { echo "pfh-agent: $DIR không thuộc root và không có user dịch vụ; từ chối chạy bằng root. Cài lại bằng install.sh." >&2; exit 1; }
command -v runuser >/dev/null 2>&1 || { echo "pfh-agent: thiếu 'runuser' (gói util-linux); không chạy mã của $DIR bằng root." >&2; exit 1; }
# --pty (util-linux >= 2.38): the service-user process gets its own pseudo-terminal, not root's tty, so it cannot
# inject keystrokes with TIOCSTI. Older runuser: kernels >= 6.2 disable TIOCSTI by default (dev.tty.legacy_tiocsti=0).
SS=""; runuser --help 2>&1 | grep -q -- '--pty' && SS="--pty"
if [ "${1:-}" != "pair" ]; then exec runuser $SS -u "$SVC" -- "$BIN" "$@"; fi

# pair: the network + approval part runs as the service user into a private temp file; root then installs the token.
shift
srv=$(sed -n 's/^PFH_SERVER=//p' "$ENVF" 2>/dev/null | tail -n 1)
allow=""
grep -qx 'PFH_ALLOW_HTTP=1' "$ENVF" 2>/dev/null && allow=1
nosvc=0
for a in "$@"; do [ "$a" = "--no-service" ] && nosvc=1; done
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT INT TERM
chown "$SVC" "$T" && chmod 700 "$T" || exit 1
if [ -n "$srv" ]; then set -- --server "$srv" "$@"; fi
runuser $SS -u "$SVC" -- env -i PATH=/usr/sbin:/usr/bin:/sbin:/bin LANG=C.UTF-8 TERM="${TERM:-dumb}" ${allow:+PFH_ALLOW_HTTP=1} \
  "$BIN" pair "$@" --config "" --env-file "$T/env" --no-service
rc=$?
[ "$rc" -eq 0 ] || exit "$rc"
tok=$(sed -n 's/^PFH_TOKEN=//p' "$T/env" 2>/dev/null | tail -n 1)
nsrv=$(sed -n 's/^PFH_SERVER=//p' "$T/env" 2>/dev/null | head -n 1)
case "$tok" in ''|*[!A-Za-z0-9_.~+/=-]*) echo "pfh-agent: token nhận về không hợp lệ" >&2; exit 1 ;; esac
umask 077
NEW="$ENVF.new.$$"
if [ -f "$ENVF" ]; then
  { grep -v '^PFH_TOKEN=' "$ENVF"; echo "PFH_TOKEN=$tok"; } > "$NEW" || exit 1
else
  case "$nsrv" in http://*|https://*) ;; *) echo "pfh-agent: địa chỉ hub không hợp lệ" >&2; exit 1 ;; esac
  # strict: the env file may later be sourced by root (". /etc/pfh-agent.env"), so no shell metacharacters
  printf '%s' "$nsrv" | grep -Eqx 'https?://[A-Za-z0-9.:_-]+|https?://\[[0-9A-Fa-f:.]+\](:[0-9]+)?|https?://[A-Za-z0-9.:_-]+/[A-Za-z0-9._~/-]*' \
    || { echo "pfh-agent: địa chỉ hub không hợp lệ" >&2; exit 1; }
  { echo "PFH_SERVER=$nsrv"; echo "PFH_TOKEN=$tok"; } > "$NEW" || exit 1
fi
chmod 600 "$NEW" && mv -f "$NEW" "$ENVF" || exit 1
echo "Ghép nối thành công! Đã lưu token vào $ENVF"
if [ "$nosvc" = 0 ] && [ -f /etc/systemd/system/pfh-agent.service ] && command -v systemctl >/dev/null 2>&1; then
  systemctl enable pfh-agent >/dev/null 2>&1; systemctl restart pfh-agent && echo "Đã khởi động lại dịch vụ pfh-agent."
fi
exit 0
WRAPEOF
chmod 755 /usr/local/bin/pfh-agent

# Không bao giờ bật dịch vụ khi chưa có token: ghép nối bằng mã (foreground, không cần nhập gì).
if [ -z "$PFH_TOKEN" ]; then
  log "Chưa có token: ghép nối bằng mã"
  if ! /usr/local/bin/pfh-agent pair --server "$PFH_SERVER" --no-service; then
    echo "Ghép nối chưa thành công; dịch vụ CHƯA được bật."
    echo "Chạy lại:  sudo pfh-agent pair"
    echo "Sau đó:    sudo systemctl enable --now pfh-agent"
    exit 1
  fi
fi

if have systemctl; then
  systemctl daemon-reload
  systemctl enable --now pfh-agent
  systemctl restart pfh-agent
  log "Xong. Xem log: journalctl -u pfh-agent -f"
else
  log "Không có systemd — đã cài xong nhưng dịch vụ chưa chạy. Chạy thủ công:"
  echo "    set -a; . /etc/pfh-agent.env; set +a"
  if [ "$RUN_USER" = "root" ]; then
    echo "    /opt/pfh-agent/bin/pfh-agent"
  else
    echo "    su -s /bin/sh $RUN_USER -c /opt/pfh-agent/bin/pfh-agent   # (hoặc dùng runit/supervisord/init của bạn)"
  fi
fi
