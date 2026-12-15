# OC Tunneled Macro Importer

SBC (tunneled mode) version of OpenCreator Macro Importer, in Python (standard library only, Python 3.7+).
It watches a Fluidd-format `macros.json` and imports it into the Fluidd and/or Mainsail installed on the SBC,
adding the `C5_DRYER_*` macros and sorting the other Klipper macros into categories (same rules as the SoC version).

Install on the SBC (as normal user): `oc-plugin install https://github.com/pappicio/oc-tunneled-macro-importer`

## Where it looks

| What | Looked for in (first found wins) |
|---|---|
| Source `macros.json` | `$OC_PLUGIN_DATA/macros.json`, `~/printer_data/config/macros.json`, `~/printer_data/macros.json` |
| Fluidd / Mainsail | `~/fluidd`, `~/mainsail`, `/var/www/...`, `/usr/share/nginx/...`, `root` lines of the nginx config |
| Klipper config | `$OC_CONFIG_DIR`, else `~/printer_data/config` |
| Moonraker | `$OC_MOONRAKER_URL`, else `http://127.0.0.1:7125` |

Override with `MI_SOURCE`, `MI_FLUIDD_DIR`, `MI_MAINSAIL_DIR`, `MI_CONFIG_DIR`, `MI_MOONRAKER_URL`, `MI_INTERVAL`.

## Commands

    python3 scripts/macro_importer.py where    # show the paths it uses
    python3 scripts/macro_importer.py force    # new import into every installed interface
    oc-plugin logs oc-tunneled-macro-importer

Backups of what it replaces: `<data>/backups/`. Baselines: `<data>/last-successful-*.json`.
