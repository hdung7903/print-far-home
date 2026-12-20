#!/bin/sh
# Print Far Home agent installer (Linux as root / macOS as user).
# Usage: PFH_SERVER=https://print.example.com PFH_TOKEN=xxxx sh install.sh
set -eu

: "${PFH_SERVER:?Thiếu PFH_SERVER}"
: "${PFH_TOKEN:?Thiếu PFH_TOKEN}"
PFH_SERVER=${PFH_SERVER%/}
PKG_URL="$PFH_SERVER/agent/pfh_agent.tar.gz"

log() { printf '==> %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

if [ "$(uname -s)" = "Darwin" ]; then
  have python3 || { echo "Cần python3 (xcode-select --install hoặc brew install python)"; exit 1; }
  DIR="$HOME/.pfh-agent"
  log "Tạo venv tại $DIR"
  python3 -m venv "$DIR/venv"
  "$DIR/venv/bin/pip" install --quiet --upgrade pip
  "$DIR/venv/bin/pip" install --quiet --upgrade "$PKG_URL"
  PLIST="$HOME/Library/LaunchAgents/vn.printfarhome.agent.plist"
  mkdir -p "$HOME/Library/LaunchAgents"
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
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>$DIR/agent.log</string>
  <key>StandardOutPath</key><string>$DIR/agent.log</string>
</dict></plist>
PLISTEOF
  chmod 600 "$PLIST"
  launchctl unload "$PLIST" 2>/dev/null || true
  launchctl load "$PLIST"
  log "Xong. Log: $DIR/agent.log (macOS: hãy thêm máy in Brother trong System Settings > Printers)"
  exit 0
fi

[ "$(id -u)" -eq 0 ] || { echo "Hãy chạy bằng root (sudo)."; exit 1; }

if have apt-get; then
  log "Cài gói bằng apt"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -y
  apt-get install -y cups printer-driver-brlaser printer-driver-ptouch python3 python3-venv python3-pip usbutils
elif have dnf; then
  log "Cài gói bằng dnf"
  dnf install -y cups python3 python3-pip usbutils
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

log "Tạo venv /opt/pfh-agent"
python3 -m venv /opt/pfh-agent
/opt/pfh-agent/bin/pip install --quiet --upgrade pip
/opt/pfh-agent/bin/pip install --quiet --upgrade "$PKG_URL"

log "Ghi /etc/pfh-agent.env"
umask 077
cat > /etc/pfh-agent.env <<ENVEOF
PFH_SERVER=$PFH_SERVER
PFH_TOKEN=$PFH_TOKEN
PFH_ONLY_BROTHER=true
PFH_AUTO_SETUP=true
ENVEOF
chmod 600 /etc/pfh-agent.env
umask 022

log "Tạo dịch vụ systemd pfh-agent"
cat > /etc/systemd/system/pfh-agent.service <<'UNITEOF'
[Unit]
Description=Print Far Home agent
After=network-online.target cups.service
Wants=network-online.target

[Service]
EnvironmentFile=/etc/pfh-agent.env
ExecStart=/opt/pfh-agent/bin/pfh-agent
User=root
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl daemon-reload
systemctl enable --now pfh-agent
systemctl restart pfh-agent
log "Xong. Xem log: journalctl -u pfh-agent -f"
