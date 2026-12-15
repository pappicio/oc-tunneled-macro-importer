#!/bin/sh
# Service started by oc-plugin on the SBC (foreground; oc-plugin restarts it if it exits).
PLUGIN_DIR=${OC_PLUGIN_DIR:-$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)}
exec python3 "$PLUGIN_DIR/scripts/macro_importer.py" daemon
