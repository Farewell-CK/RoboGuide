#!/usr/bin/env bash
# Runs once per minute under the existing GPU account; never changes system routes.
set -euo pipefail
umask 077
NAVI_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$NAVI_ROOT"
mkdir -p run logs
chmod 700 run logs
exec 9>run/watchdog.lock
flock -n 9 || exit 0
ensure_process() {
  local navi_name="$1" navi_binary="$2" navi_pid=''
  shift 2
  if test -r "run/$navi_name.pid"; then navi_pid=$(cat "run/$navi_name.pid"); fi
  if [[ "$navi_pid" =~ ^[0-9]+$ ]] &&
     test "$(readlink -f "/proc/$navi_pid/exe" 2>/dev/null || true)" = "$(readlink -f "$navi_binary")" &&
     tr '\0' '\n' < "/proc/$navi_pid/cmdline" | grep -Fq "$NAVI_ROOT/"; then
    return
  fi
  if test -f "logs/$navi_name.log" && test "$(stat -c %s "logs/$navi_name.log")" -gt 2097152; then
    mv "logs/$navi_name.log" "logs/$navi_name.previous.log"
  fi
  nohup "$navi_binary" "$@" >>"logs/$navi_name.log" 2>&1 </dev/null 9>&- &
  echo $! >"run/$navi_name.pid"
  echo "$(date -Is) started NAVI $navi_name"
}
ensure_process gateway /usr/bin/node "$NAVI_ROOT/gateway.cjs" "$NAVI_ROOT/private/gateway.json"
if test -f private/tunnel.json; then
  mapfile -t navi_target < <(python3 - "$NAVI_ROOT/private/tunnel.json" <<'PY'
import ipaddress,json,sys
c=json.load(open(sys.argv[1]))
ip=ipaddress.ip_address(c['host'])
assert ip.version == 4 and ip.is_global
port=int(c.get('port',22)); assert 1 <= port <= 65535
print(ip); print(port)
PY
  )
  test "${#navi_target[@]}" -eq 2
  test -s private/cloud-known-hosts
  ensure_process tunnel /usr/bin/ssh -NT -F /dev/null \
    -i "$NAVI_ROOT/private/tunnel_ed25519" \
    -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes \
    -o UserKnownHostsFile="$NAVI_ROOT/private/cloud-known-hosts" \
    -o ExitOnForwardFailure=yes -o ConnectTimeout=15 \
    -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
    -o LogLevel=ERROR -R 127.0.0.1:19010:127.0.0.1:19000 \
    -p "${navi_target[1]}" "navi-tunnel@${navi_target[0]}"
fi
