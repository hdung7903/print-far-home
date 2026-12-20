#!/bin/sh
set -e
mkdir -p /var/run/cups
cupsd -f &
i=0
until LC_ALL=C lpstat -r 2>/dev/null | grep -q "scheduler is running"; do
  i=$((i+1)); [ "$i" -gt 30 ] && break
  sleep 1
done
exec pfh-agent "$@"
