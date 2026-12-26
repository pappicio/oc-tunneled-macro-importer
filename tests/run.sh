#!/bin/sh
# Compares the Python importer with the native C one (BIN) on a fake Moonraker, then exercises the daemon.
# Usage: BIN=/path/to/host-built/macro-importer sh tests/run.sh   (BIN optional: skips the C comparison)
set -eu
HERE=$(cd "$(dirname "$0")/.." && pwd)
IMP="$HERE/scripts/macro_importer.py"
PY=${PYTHON:-python3}
W=$(mktemp -d); PORT=17126
trap 'kill $(cat "$W/fake.pid" 2>/dev/null) $DPID 2>/dev/null || true; rm -rf "$W"' EXIT
mkdir -p "$W/cfg" "$W/tmp" "$W/data"; DPID=""
start_fake() { "$PY" -I "$HERE/tests/fake_moonraker.py" $PORT & echo $! > "$W/fake.pid"; sleep 0.7; }
stop_fake()  { kill "$(cat "$W/fake.pid")"; wait "$(cat "$W/fake.pid")" 2>/dev/null || true; }
dump()       { "$PY" -I -c "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:$PORT/_dump').read().decode())"; }
norm() { "$PY" -I -c "
import json,re,sys
t=sys.stdin.read(); seen={}
def r(m): return seen.setdefault(m.group(0),'U%d'%len(seen))
t=re.sub(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',r,t)
print(json.dumps(json.loads(t),indent=1,sort_keys=True))"; }
export MI_MOONRAKER_URL=http://127.0.0.1:$PORT MI_PORT=$PORT MI_CONFIG_DIR="$W/cfg" MI_BACKUP_DIR="$W/backups" MI_DATA_DIR="$W/data" MI_TMP_DIR="$W/tmp"
fail=0
printf '[gcode_macro C5_DRYER_START]\ngcode:\n[gcode_macro C5_DRYER_STOP]\n [gcode_macro C5_DRYER_INDENTED]\n[gcode_macro OTHER]\n' > "$W/cfg/printer.dryer.cfg"
echo '[include printer.dryer.cfg]' > "$W/cfg/printer.accessory.dryer.cfg"
if [ -n "${BIN:-}" ]; then
  for target in fluidd mainsail; do
    start_fake; "$BIN" import "$HERE/tests/macros.json" $target >/dev/null; dump | norm > "$W/c.$target"; stop_fake
    start_fake; "$PY" -I "$IMP" import "$HERE/tests/macros.json" $target >/dev/null; dump | norm > "$W/p.$target"; stop_fake
    if diff -u "$W/c.$target" "$W/p.$target" > "$W/d"; then echo "PASS identical to the C version: $target"; else echo "FAIL $target"; cat "$W/d"; fail=1; fi
  done
fi
start_fake; "$PY" -I "$IMP" import "$HERE/tests/macros.json" mainsail >/dev/null
ls "$W/backups" | grep -q mainsail && echo "PASS backup written" || { echo "FAIL no backup"; fail=1; }
dump | "$PY" -I -c "
import json,sys
d=json.load(sys.stdin)['mainsail']['macros']
assert d['mode']=='expert'
g={x['name']:x for x in d['macrogroups'].values()}
assert 'VDS Macros' in g and [m['name'] for m in g['VDS Macros']['macros']]==['C5_DRYER_START','C5_DRYER_STOP'], g.get('VDS Macros')
assert 'g-print' in d['macrogroups'] and g['Print']['macros'], 'existing group id must be reused'
print('PASS mainsail structure, VDS macros, group id reused')" || fail=1
stop_fake
echo '{"x":1}' > "$W/bad.json"
"$PY" -I "$IMP" import "$W/bad.json" fluidd 2>/dev/null && { echo "FAIL bad json accepted"; fail=1; } || echo "PASS bad json rejected"
"$PY" -I "$IMP" import "$HERE/tests/macros.json" mainsail 2>/dev/null && { echo "FAIL import without moonraker"; fail=1; } || echo "PASS moonraker down -> error"
# daemon
mkdir -p "$W/fluidd" "$W/mainsail"; cp "$HERE/tests/macros.json" "$W/source.json"; start_fake
MI_SOURCE="$W/source.json" MI_FLUIDD_DIR="$W/fluidd" MI_MAINSAIL_DIR="$W/mainsail" MI_INTERVAL=1 "$PY" -I "$IMP" daemon > "$W/daemon.log" 2>&1 & DPID=$!
sleep 3
[ -f "$W/data/last-successful-fluidd.json" ] && [ -f "$W/data/last-successful-mainsail.json" ] && echo "PASS daemon first import" || { echo "FAIL first import"; cat "$W/daemon.log"; fail=1; }
n1=$(grep -c "Detected new" "$W/daemon.log"); sleep 2; n2=$(grep -c "Detected new" "$W/daemon.log")
[ "$n1" = "$n2" ] && echo "PASS idle when unchanged" || { echo "FAIL re-imported"; fail=1; }
MI_SOURCE="$W/source.json" MI_FLUIDD_DIR="$W/fluidd" MI_MAINSAIL_DIR="$W/mainsail" "$PY" -I "$IMP" daemon 2>&1 | grep -q "already running" && echo "PASS second instance refused" || { echo "FAIL two instances"; fail=1; }
sed -i 's/MY_MACRO/MY_MACRO2/' "$W/source.json"; sleep 3
dump | grep -q MY_MACRO2 && echo "PASS re-import on change" || { echo "FAIL change"; cat "$W/daemon.log"; fail=1; }
MI_FLUIDD_DIR="$W/fluidd" MI_MAINSAIL_DIR="$W/mainsail" "$PY" -I "$IMP" force >/dev/null; sleep 3
[ ! -f "$W/tmp/opencreator-macro-importer-force-fluidd" ] && [ "$(grep -c 'Detected new' "$W/daemon.log")" -gt "$n2" ] && echo "PASS force import" || { echo "FAIL force"; fail=1; }
kill $DPID; sleep 2; kill -0 $DPID 2>/dev/null && { echo "FAIL daemon did not stop"; fail=1; } || echo "PASS daemon stops on SIGTERM"
stop_fake
[ $fail = 0 ] && echo "ALL OK" || { echo FAILURES; exit 1; }
