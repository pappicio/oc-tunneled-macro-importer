#!/bin/sh
# oc-plugin stops the service. Macros already imported stay in Fluidd/Mainsail; backups stay in the data folder.
rm -f /tmp/opencreator-macro-importer-force-fluidd /tmp/opencreator-macro-importer-force-mainsail
echo "OC Tunneled Macro Importer removed. Imported macros and backups were preserved."
