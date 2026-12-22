#!/bin/sh
set -e
mkdir -p /run/cups /var/spool/cups /var/log/cups
/usr/sbin/cupsd -f &
i=0
until LC_ALL=C lpstat -r 2>/dev/null | grep -q "scheduler is running"; do
  i=$((i+1)); [ "$i" -gt 40 ] && { echo "CUPS failed to start"; exit 1; }
  sleep 0.5
done
# Brother-named queue on the file backend, with the real brlaser PPD (so options/capabilities come from a real driver).
lpadmin -p Brother_HL_L2350DW -E -v pfhfile:/out -m drv:///brlaser.drv/brl2360d.ppd -D "Brother HL-L2350DW series" 2>&1 | grep -v deprecated || true
cupsenable Brother_HL_L2350DW; cupsaccept Brother_HL_L2350DW
touch /tmp/agent-ready
exec sleep infinity
