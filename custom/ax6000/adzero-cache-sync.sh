#!/bin/sh
# This private deployment already provides the protected controller curl config.
# Called only after an AdZero-triggered Nikki restart; no daemon or cron job.
set -eu
umask 077
auth=/etc/ax6000-private/controller.curl
base=http://192.168.6.1:9090
runtime=/etc/nikki/run/config.yaml
tmp=$(mktemp /tmp/adzero-cache-sync.XXXXXX)
trap 'rm -f "$tmp"' EXIT HUP INT TERM
expected=absent
if yq -e '.rule-providers | has("adzero-dns")' "$runtime" >/dev/null 2>&1; then
    expected=$(wc -l </etc/nikki/run/providers/rule/adzero.txt | tr -d ' ')
fi
ready=0
i=0
while [ "$i" -lt 30 ]; do
    if curl -fsS --max-time 2 -K "$auth" "$base/providers/rules" >"$tmp" 2>/dev/null; then
        actual=$(jq -r '.providers["adzero-dns"].ruleCount // "absent"' "$tmp")
        if [ "$actual" = "$expected" ]; then ready=1; break; fi
    fi
    i=$((i+1)); sleep 1
done
[ "$ready" = 1 ] || { echo 'AdZero provider readiness unconfirmed' >&2; exit 1; }
# Do not flush Fake-IP mappings or active connections.
curl -fsS --max-time 5 -K "$auth" -X POST "$base/cache/dns/flush" >/dev/null
printf 'AdZero provider ready; DNS answers refreshed\n'
