#!/usr/bin/env python3
"""OpenCreator Macro Importer for SBC (tunneled mode). Python port of the native SoC importer.

  macro_importer.py daemon                       watch macros.json, import into Fluidd / Mainsail
  macro_importer.py import FILE fluidd|mainsail  one-shot import
  macro_importer.py force                        request a new import for every installed interface
  macro_importer.py where                        show the paths it would use
"""
import filecmp
import fcntl
import glob
import json
import os
import re
import shutil
import signal
import sys
import time
import urllib.request
import uuid
from datetime import datetime

HOME = os.path.expanduser("~")
PLUGIN_DIR = os.environ.get("OC_PLUGIN_DIR") or os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.environ.get("MI_DATA_DIR") or os.environ.get("OC_PLUGIN_DATA") or os.path.join(PLUGIN_DIR, "data")
BACKUP_DIR = os.environ.get("MI_BACKUP_DIR") or os.path.join(DATA_DIR, "backups")
CONFIG_DIR = os.environ.get("MI_CONFIG_DIR") or os.environ.get("OC_CONFIG_DIR") or os.path.join(HOME, "printer_data", "config")
TMP_DIR = os.environ.get("MI_TMP_DIR", "/tmp")
MOONRAKER = (os.environ.get("MI_MOONRAKER_URL") or os.environ.get("OC_MOONRAKER_URL") or "http://127.0.0.1:7125").rstrip("/")
INTERVAL = int(os.environ.get("MI_INTERVAL") or 10)
TIMEOUT = 8
TARGETS = ("fluidd", "mainsail")

# Where the Fluidd-format macros.json can be (first existing file wins).
SOURCE_CANDIDATES = [
    os.path.join(DATA_DIR, "macros.json"),
    os.path.join(CONFIG_DIR, "macros.json"),
    os.path.join(os.path.dirname(CONFIG_DIR), "macros.json"),
]
# Where the web interfaces can be installed (also read from the nginx config).
WEB_CANDIDATES = {
    "fluidd": [os.path.join(HOME, "fluidd"), "/var/www/fluidd", "/usr/share/nginx/fluidd", "/opt/fluidd"],
    "mainsail": [os.path.join(HOME, "mainsail"), "/var/www/mainsail", "/usr/share/nginx/mainsail", "/opt/mainsail"],
}

RULES = [
    ("AFC", r"AFC"),
    ("MIDI", r"MIDI"),
    ("NOZZLES", r"NOZZLE"),
    ("Motors", r"MOTOR|VREF|STEPPER"),
    ("Calibrations", r"CALIB|MESH|RESONANCE|SHAPER|VFA|SCREWS_TILT|BELTS_RESPONSES|VIBRATIONS_PROFILE|EXCITATE_AXIS|BABYSTEP|LEVEL_SAVE|CENTER_Z"),
    ("Filament", r"FILAMENT|PURGE|TOOL_LOAD"),
    ("Toolhead", r"TOOL_SELECT|SELECT_TOOL|UNSELECT_TOOL|CHANGE_TOOL|TOOLCHANGE"),
    ("Timelapse", r"TIMELAPSE|HYPERLAPSE|STREAM_DELAY"),
    ("Print", r"PRINT|CANCEL_PRINT|START_PRINT|PAUSE|RESUME|SMART_PARK|SET_PAUSE|SET_PRINT_STATS"),
    ("System", r"CREATOR5|SCREEN_|SPEGNI_STAMPANTE"),
    ("On / Off", r"NOTIFY_(ON|OFF)|PURGE_LINE_(ON|OFF)"),
]
RULES = [(c, re.compile(p, re.IGNORECASE)) for c, p in RULES]


def log(msg):
    print("%s [macro-importer] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------- paths
def find_source():
    forced = os.environ.get("MI_SOURCE")
    if forced:
        return forced if os.path.isfile(forced) else None
    return next((p for p in SOURCE_CANDIDATES if os.path.isfile(p)), None)


def nginx_roots(name):
    roots = []
    for conf in glob.glob("/etc/nginx/sites-enabled/*") + glob.glob("/etc/nginx/conf.d/*.conf"):
        try:
            with open(conf, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        for m in re.finditer(r"^\s*root\s+([^;\s]+)\s*;", text, re.M):
            if name in m.group(1).lower():
                roots.append(m.group(1))
    return roots


def web_dir(name):
    forced = os.environ.get("MI_%s_DIR" % name.upper())
    if forced:
        return forced if os.path.isdir(forced) else None
    return next((p for p in WEB_CANDIDATES[name] + nginx_roots(name) if os.path.isdir(p)), None)


# ---------------------------------------------------------------- Moonraker
def http(method, path, body=None):
    data = None if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    req = urllib.request.Request(MOONRAKER + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.status, json.loads(r.read().decode("utf-8") or "null")


def db_get(ns, key):
    try:
        return http("GET", "/server/database/item?namespace=%s&key=%s" % (ns, key))[1]["result"]["value"]
    except Exception:
        return None


def db_post(ns, key, value):
    try:
        status = http("POST", "/server/database/item", {"namespace": ns, "key": key, "value": value})[0]
    except Exception as exc:
        raise RuntimeError("Moonraker database POST %s/%s failed (%s)" % (ns, key, exc))
    return status


def object_names():
    try:
        objs = http("GET", "/printer/objects/list")[1]["result"]["objects"]
    except Exception:
        raise RuntimeError("Could not read /printer/objects/list from Moonraker")
    return sorted(o for o in objs if isinstance(o, str))


def macro_objects():
    return [o[12:] for o in object_names() if o.startswith("gcode_macro ")]


# ---------------------------------------------------------------- macro list helpers
def has_macro(stored, name):
    return any(isinstance(m.get("name"), str) and m["name"].lower() == name.lower() for m in stored)


def ensure_category(src, name):
    cats = src["categories"]
    for c in cats:
        if isinstance(c.get("name"), str) and c["name"].lower() == name.lower():
            return c
    cat = {"id": str(uuid.uuid4()), "name": name}
    cats.append(cat)
    if not isinstance(src.get("expanded"), list):
        src["expanded"] = []
    src["expanded"].append(len(cats))
    return cat


def add_macro(src, cat, name):
    src["stored"].append({"alias": "", "visible": True, "disabledWhilePrinting": True,
                          "color": "", "categoryId": cat["id"], "name": name})


def add_vds_macros(src):
    acc = os.path.join(CONFIG_DIR, "printer.accessory.dryer.cfg")
    cfg = os.path.join(CONFIG_DIR, "printer.dryer.cfg")
    if not (os.path.isfile(acc) and os.path.isfile(cfg)):
        return
    with open(cfg, encoding="utf-8", errors="replace") as f:
        names = re.findall(r"^\[gcode_macro (C5_DRYER_\w+)\]", f.read(), re.M)
    if not names:
        return
    cat = ensure_category(src, "VDS Macros")
    added = 0
    for name in names:
        if not has_macro(src["stored"], name):
            add_macro(src, cat, name)
            added += 1
    print("  VDS Macros added: %d" % added)


def categorize_macros(src):
    counts = {}
    for name in macro_objects():
        if name.startswith("_") or has_macro(src["stored"], name):
            continue
        for category, rx in RULES:
            if rx.search(name):
                add_macro(src, ensure_category(src, category), name)
                counts[category] = counts.get(category, 0) + 1
                break
    for category, n in counts.items():
        print("  %s: %d macros added" % (category, n))


# ---------------------------------------------------------------- targets
def backup(ns, value):
    if value is None:
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, "macros_backup_%s_%d.json" % (ns, time.time_ns()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")
    print("backup: %s" % path)


def to_fluidd(src):
    backup("fluidd", db_get("fluidd", "macros"))
    print("fluidd: %d" % db_post("fluidd", "macros", src))


def macro_group(name, entries):
    return {"name": name, "color": "primary", "colorCustom": "#fff",
            "showInStandby": True, "showInPause": True, "showInPrinting": True,
            "macros": [{"pos": i + 1, "name": n, "color": "group", "showInStandby": True,
                        "showInPrinting": True, "showInPause": True} for i, n in enumerate(entries)]}


def to_mainsail(src):
    cur = db_get("mainsail", "macros")
    if not isinstance(cur, dict) or not cur:
        cur = {"mode": "expert", "macrogroups": {}}
    backup("mainsail", cur)
    cur["mode"] = "expert"
    if not isinstance(cur.get("macrogroups"), dict):
        cur["macrogroups"] = {}
    groups = cur["macrogroups"]
    by_name = {g.get("name"): gid for gid, g in groups.items() if isinstance(g, dict)}

    for cat in src["categories"]:
        if not isinstance(cat.get("name"), str) or not isinstance(cat.get("id"), str):
            continue
        entries = [m["name"] for m in src["stored"] if m.get("categoryId") == cat["id"] and isinstance(m.get("name"), str)]
        groups[by_name.get(cat["name"]) or str(uuid.uuid4())] = macro_group(cat["name"], entries)
        print("  %s: %d macros" % (cat["name"], len(entries)))

    used = {m["name"].upper() for g in groups.values() if g.get("name") != "Non categorizzate"
            for m in g.get("macros", []) if isinstance(m.get("name"), str)}
    orphans = [n for n in macro_objects() if n.upper() not in used and not n.startswith("_")]
    if orphans:
        groups[by_name.get("Non categorizzate") or str(uuid.uuid4())] = macro_group("Non categorizzate", orphans)
        print("  Non categorizzate: %d macros" % len(orphans))

    print("Total in source JSON: %d" % len(src["stored"]))
    print("mainsail: %d" % db_post("mainsail", "macros", cur))


def import_file(path, target):
    with open(path, encoding="utf-8") as f:
        src = json.load(f)
    if not isinstance(src, dict) or not isinstance(src.get("stored"), list) or not isinstance(src.get("categories"), list):
        raise ValueError("Invalid Fluidd macros.json structure")
    add_vds_macros(src)
    categorize_macros(src)
    (to_fluidd if target == "fluidd" else to_mainsail)(src)


# ---------------------------------------------------------------- daemon
def force_file(target):
    return os.path.join(TMP_DIR, "opencreator-macro-importer-force-%s" % target)


def sync_target(source, target):
    if not web_dir(target):
        return
    state = os.path.join(DATA_DIR, "last-successful-%s.json" % target)
    snap = os.path.join(DATA_DIR, ".candidate-%s.json" % target)
    forced = os.path.exists(force_file(target))
    if not forced and os.path.isfile(state) and filecmp.cmp(source, state, shallow=False):
        return
    try:
        shutil.copyfile(source, snap)
        if not filecmp.cmp(source, snap, shallow=False):
            log("Source changed while being copied; retrying next cycle.")
            os.unlink(snap)
            return
    except OSError as exc:
        log("Could not snapshot source for %s: %s" % (target, exc))
        return
    log("Detected new/changed macros.json; importing to %s." % target)
    try:
        import_file(snap, target)
    except Exception as exc:
        log("ERROR: %s" % exc)
        log("Import to %s failed; previous baseline preserved." % target)
        os.unlink(snap)
        return
    os.replace(snap, state)
    if forced and os.path.exists(force_file(target)):
        os.unlink(force_file(target))
    log("Import to %s completed; saved comparison baseline." % target)


def daemon():
    os.makedirs(DATA_DIR, exist_ok=True)
    lock = open(os.path.join(DATA_DIR, ".daemon.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("Another monitor is already running.")
        return 0
    stop = []
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.append(1))
    log("Monitor started; polling interval: %ds" % INTERVAL)
    last = None
    while not stop:
        source = find_source()
        if source is None:
            if last != "missing":
                log("Source macros.json not found; waiting. Put it in %s" % SOURCE_CANDIDATES[1])
            last = "missing"
        else:
            if last != source:
                log("Source: %s" % source)
            last = source
            for target in TARGETS:
                sync_target(source, target)
        for _ in range(INTERVAL):
            if stop:
                break
            time.sleep(1)
    log("Monitor stopped.")
    return 0


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "daemon" and len(argv) == 2:
        return daemon()
    if cmd == "import" and len(argv) == 4 and argv[3] in TARGETS:
        try:
            import_file(argv[2], argv[3])
        except Exception as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1
        return 0
    if cmd == "force":
        for t in TARGETS:
            if web_dir(t):
                open(force_file(t), "w").close()
                print("Forced import requested for %s." % t)
        return 0
    if cmd == "where":
        print("moonraker :", MOONRAKER)
        print("source    :", find_source() or "NOT FOUND (looked in: %s)" % ", ".join(SOURCE_CANDIDATES))
        print("config dir:", CONFIG_DIR)
        for t in TARGETS:
            print("%-10s:" % t, web_dir(t) or "not installed")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
