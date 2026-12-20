#!/bin/sh
set -e
mkdir -p /var/run/cups
cupsd -f &
i=0
until lpstat -r >/dev/null 2>&1; do
  i=$((i+1)); [ "$i" -gt 30 ] && break
  sleep 1
done
exec pfh-agent "$@"
