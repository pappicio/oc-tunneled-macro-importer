#!/bin/sh
if [ -d /usr/data/opencreator ]; then
    echo "ERROR: this is the printer, and this plugin is for the SBC."
    echo "On the printer: oc-plugin install https://github.com/pappicio/opencreator_macro_importer"
    exit 1
fi
set -eu
PLUGIN_DIR=${OC_PLUGIN_DIR:-$(CDPATH= cd -- "$(dirname "$0")" && pwd)}
# Other side (SoC / SBC), mDNS, API Server and Mode Monitor: asks, and installs only what is missing. Never fatal.
sh "$PLUGIN_DIR/scripts/oc-peer.sh" sbc "${1:-}" || true
command -v python3 >/dev/null 2>&1 || { echo "ERROR: python3 is required."; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 7))' || { echo "ERROR: Python 3.7 or newer is required."; exit 1; }
python3 -m py_compile "$PLUGIN_DIR/scripts/macro_importer.py"
rm -rf "$PLUGIN_DIR/scripts/__pycache__"
chmod 755 "$PLUGIN_DIR/scripts/macro_importer.py" "$PLUGIN_DIR/scripts/start.sh" 2>/dev/null || true
mkdir -p "${OC_PLUGIN_DATA:-$PLUGIN_DIR/data}"
echo "OC Tunneled Macro Importer installed. Paths in use:"
python3 "$PLUGIN_DIR/scripts/macro_importer.py" where || true
echo "oc-plugin starts the monitor. Log: oc-plugin logs oc-tunneled-macro-importer"
