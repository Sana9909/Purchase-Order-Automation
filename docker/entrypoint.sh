#!/bin/bash
# The attachment service also runs the malware scanner. If either stops, the container stops and is restarted.
set -euo pipefail
if [[ " $* " != *" attachment "* ]] || [[ "${PO_CONSUMERS_ENABLED:-true}" == "false" ]]; then
  exec poauto "$@"
fi
freshclam --foreground --stdout || [[ -s /var/lib/clamav/main.cvd ]]   # old definitions are allowed for a while; none are not
clamd --foreground & clam=$!
freshclam --daemon --foreground --checks=12 --stdout &
for _ in $(seq 180); do (echo > /dev/tcp/127.0.0.1/3310) 2>/dev/null && break; sleep 1; done
poauto "$@" & app=$!
trap 'kill -TERM "$app" 2>/dev/null' TERM INT
wait -n "$clam" "$app" || true
kill -TERM "$app" 2>/dev/null || true
wait "$app" || true
kill "$clam" 2>/dev/null || true
