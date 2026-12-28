#!/usr/bin/env python3
"""OpenCreator Macro Importer for SBC (tunneled mode). Python port of the native SoC importer.

  macro_importer.py daemon                       regroup when Klipper restarts or macros.json changes
  macro_importer.py plan [FILE]                  show the groups, write nothing
  macro_importer.py import FILE fluidd|mainsail  one-shot import, FILE is the macros.json to use
  macro_importer.py force                        rebuild the groups from scratch at the next cycle
  macro_importer.py where                        show the paths it would use

The macros are the ones Klipper has loaded; macros.json only suggests their category.
"""
import copy
import fcntl
import glob
import json
import os
import re
import signal
import sys
import time
import urllib.error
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
    os.path.join(HOME, "opencreator-tunnel", "pi", "fluidd", "macros.json"),   # changes with the OpenCreator updates
]
# Where the web interfaces can be installed (also read from the nginx config).
WEB_CANDIDATES = {
    "fluidd": [os.path.join(HOME, "fluidd"), "/var/www/fluidd", "/usr/share/nginx/fluidd", "/opt/fluidd"],
    "mainsail": [os.path.join(HOME, "mainsail"), "/var/www/mainsail", "/usr/share/nginx/mainsail", "/opt/mainsail"],
}

# First match wins. "On / Off" goes first: C5_MISC_PURGE_LINE_ON is a switch, not a filament macro.
RULES = [
    ("On / Off", r"^C5_MISC_.*_(ON|OFF)$|NOTIFY_(ON|OFF)|PURGE_LINE_(ON|OFF)"),
    ("VDS Macros", r"^C5_DRYER_"),
    ("AFC", r"AFC"),
    ("MIDI", r"MIDI"),
    ("NOZZLES", r"NOZZLE"),
    ("Motors", r"MOTOR|VREF|STEPPER"),
    ("Calibrations", r"CALIB|MESH|RESONANCE|SHAPER|VFA|SCREWS_TILT|BELTS_RESPONSES|VIBRATIONS_PROFILE|EXCITATE_AXIS|BABYSTEP|LEVEL_SAVE|CENTER_Z"),
    ("Filament", r"FILAMENT|PURGE|TOOL_LOAD|TOOL_UNLOAD|LOAD_SELECTED|LOAD_T[0-9]"),
    ("Toolhead", r"TOOL_SELECT|SELECT_TOOL|UNSELECT_TOOL|CHANGE_TOOL|TOOLCHANGE|^T[0-9]+$"),
    ("Timelapse", r"TIMELAPSE|HYPERLAPSE|STREAM_DELAY"),
    ("Print", r"PRINT|CANCEL_PRINT|START_PRINT|PAUSE|RESUME|SMART_PARK|SET_PAUSE|SET_PRINT_STATS"),
    ("System", r"CREATOR5|SCREEN_|SPEGNI|TUNNELED|REBOOT|SHUTDOWN"),
]
RULES = [(c, re.compile(p, re.IGNORECASE)) for c, p in RULES]
GCODE = re.compile(r"^[GM][0-9]+(\.[0-9]+)?$", re.IGNORECASE)   # M106 & co: overridden commands, not buttons
NO_FAMILY = ("GET", "SET", "TEST", "LIST", "START", "STOP", "RUN")
ACRONYMS = ("OC", "MPC", "MIDI", "AFC", "ACE", "WLED", "KAMP", "LED", "PID", "VDS")
# The switches between modes and screens: together in System on both machines, whichever plugin brings them
SWITCHES = re.compile(r"^(TUNNELED_MODE|SOC_MODE|SCREEN_(GRUMPY|HELIX|HAPPY))$", re.IGNORECASE)
# Folders of the config with the files of the plugins (oc-plugin, API Server, Mode Monitor, notifier): a group for each plugin
PLUGIN_FOLDERS = ("plugins", "api-server", "mode-monitor", "notifier")
REBUILD = "2"                       # when the way of grouping changes: the automatic groups are made again, once
OLD_ORPHANS = "Non categorizzate"   # group written by the versions before 1.2


def log(msg):
    print("%s [macro-importer] %s" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg), flush=True)


# ---------------------------------------------------------------- paths
def find_source():
    forced = os.environ.get("MI_SOURCE")
    if forced:
        return forced if os.path.isfile(forced) else None
    return next((p for p in SOURCE_CANDIDATES if os.path.isfile(p)), None)


def klippy_socket():
    """Klipper's socket: recreated at every Klipper (re)start, so its inode/mtime is the trigger."""
    if os.environ.get("MI_UDS"):
        return os.environ["MI_UDS"]
    try:
        with open(os.path.join(CONFIG_DIR, "moonraker.conf"), encoding="utf-8", errors="replace") as f:
            m = re.search(r"^klippy_uds_address\s*[:=]\s*(\S+)", f.read(), re.M)
        if m:
            return os.path.expanduser(m.group(1))
    except OSError:
        pass
    return os.path.join(os.path.dirname(CONFIG_DIR), "comms", "klippy.sock")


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


def db_post(ns, key, value):
    try:
        status = http("POST", "/server/database/item", {"namespace": ns, "key": key, "value": value})[0]
    except Exception as exc:
        raise RuntimeError("Moonraker database POST %s/%s failed (%s)" % (ns, key, exc))
    return status


def klippy_state():
    """startup | ready | error | shutdown, or None when Moonraker / Klipper do not answer."""
    try:
        return http("GET", "/printer/info")[1]["result"]["state"]
    except Exception:
        return None


def loaded_macros():
    try:
        objs = http("GET", "/printer/objects/list")[1]["result"]["objects"]
    except Exception:
        raise RuntimeError("Could not read /printer/objects/list from Moonraker")
    return sorted({o[12:] for o in objs if isinstance(o, str) and o.startswith("gcode_macro ")})


# ---------------------------------------------------------------- where each macro comes from
def scan_configs(path, origin, seen):
    """Follow the [include]s from printer.cfg like Klipper does; origin[MACRO] = path of the file that defines it."""
    real = os.path.realpath(path)
    if real in seen:
        return
    seen.add(real)
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().split("\n")
    except OSError:
        return
    for line in lines:
        line = line.split("#", 1)[0]
        end = line.rfind("]")
        if not line.startswith("[") or end < 0:
            continue
        head = line[1:end].strip(" \t")
        if head.startswith("include "):
            for g in sorted(glob.glob(os.path.join(os.path.dirname(path), head[8:].strip(" \t")))):
                scan_configs(g, origin, seen)
        elif head.startswith("gcode_macro "):
            origin[head[12:].strip(" \t").upper()] = path


def file_label(name):
    """printer.power_loss.cfg -> Power Loss, _oc-plugins.cfg -> OC Plugins"""
    name = os.path.basename(name)
    if name.endswith(".cfg"):
        name = name[:-4]
    if name.startswith("printer."):
        name = name[8:]
    words = [w for w in re.split(r"[-_. ]+", name) if w]
    label = " ".join(w.upper() if w.upper() in ACRONYMS else w[:1].upper() + w[1:] for w in words)
    return "Misc" if label.lower() in ("", "printer", "macro", "macros", "misc") else label


def plugin_label(path):
    """.../plugins/oc-tunneled-wled.cfg -> WLED, the same on both machines. None: not a file of a plugin."""
    if os.path.basename(os.path.dirname(path)) not in PLUGIN_FOLDERS:
        return None
    words = file_label(path).split(" ")
    while len(words) > 1 and words[0].lower() in ("oc", "opencreator", "tunneled"):
        words = words[1:]
    label = " ".join(words)
    return "OC Plugins" if label == "Plugins" else label


def family(n):
    head = n.upper().split("_", 1)[0]
    return head if "_" in n and len(head) >= 3 and head not in NO_FAMILY else None


# ---------------------------------------------------------------- the plan: [(macro, category, json entry or None)]
def make_plan(src, loaded):
    names = [n for n in loaded if not n.startswith("_") and not GCODE.match(n)]
    left = {n.upper(): n for n in names}
    cats = {c["id"]: c["name"] for c in src["categories"]
            if isinstance(c, dict) and isinstance(c.get("id"), str) and isinstance(c.get("name"), str)}
    plan = []
    for m in src["stored"]:
        if not isinstance(m, dict) or not isinstance(m.get("name"), str) or not isinstance(m.get("categoryId"), str):
            continue
        if m["name"].upper() in left and m["categoryId"] in cats:
            plan.append((left.pop(m["name"].upper()), cats[m["categoryId"]], m))
    origin, rest = {}, []
    scan_configs(os.path.join(CONFIG_DIR, "printer.cfg"), origin, set())
    for n in names:
        if n.upper() not in left:
            continue
        cat = "System" if SWITCHES.search(n) else plugin_label(origin.get(n.upper(), "")) or next((c for c, rx in RULES if rx.search(n)), None)
        if cat:
            plan.append((n, cat, None))
        else:
            rest.append(n)
    fams = [family(n) for n in rest]
    for n, f in zip(rest, fams):
        plan.append((n, f if f and fams.count(f) >= 3 else file_label(origin.get(n.upper(), "")), None))
    return Plan(plan, {file_label(origin.get(n.upper(), "")) for n in names} | {f for f in map(family, names) if f} | {"My Printer"})


class Plan(list):
    """before: the names of the groups that the versions before 1.3 could have made for these macros"""

    def __init__(self, items, before):
        super().__init__(items)
        self.before = before


def managed_names(plan, force):
    return {c.lower() for _, c, _ in plan} | {c.lower() for c, _ in RULES} | ({c.lower() for c in plan.before} if force else set())


# ---------------------------------------------------------------- merge into what the interface has now
# Only adds new macros and removes the ones Klipper no longer has. `known` are the macros placed by a previous
# run: if one is missing now, the user removed it, so it stays out. force: refill the managed groups from scratch.
def merge_mainsail(cur, src, plan, loaded, known, force, first):
    if not isinstance(cur, dict):
        cur = {}
    if not isinstance(cur.get("macrogroups"), dict):
        cur["macrogroups"] = {}
    if first or force or "mode" not in cur:
        cur["mode"] = "expert"
    groups, ours = cur["macrogroups"], managed_names(plan, force)
    alive = {n.upper() for n in loaded}

    def label(g):
        return g["name"] if isinstance(g, dict) and isinstance(g.get("name"), str) else ""

    def items(g):
        return g["macros"] if isinstance(g, dict) and isinstance(g.get("macros"), list) else []

    def upper(m):
        return m["name"].upper() if isinstance(m, dict) and isinstance(m.get("name"), str) else ""
    if not any(items(g) for g in groups.values()):
        known = set()
    added = removed = 0
    for gid in list(groups):
        g = groups[gid]
        if label(g) == OLD_ORPHANS:
            del groups[gid]
        elif items(g):
            if force and label(g).lower() in ours:
                g["macros"] = []
                continue
            keep = [m for m in items(g) if upper(m) in alive]
            removed += len(g["macros"]) - len(keep)
            if keep:
                g["macros"] = keep
            else:
                del groups[gid]
    placed = {upper(m) for g in groups.values() for m in items(g)}
    for name, cat, _ in plan:
        if name.upper() in placed or (not force and name.upper() in known):
            continue
        g = next((g for g in groups.values() if label(g).lower() == cat.lower()), None)
        if g is None:
            g = {"name": cat, "color": "primary", "colorCustom": "#fff",
                 "showInStandby": True, "showInPause": True, "showInPrinting": True, "macros": []}
            groups[str(uuid.uuid4())] = g
        if not isinstance(g.get("macros"), list):
            g["macros"] = []
        pos = max([m["pos"] for m in g["macros"] if isinstance(m, dict) and isinstance(m.get("pos"), (int, float))] or [0])
        g["macros"].append({"pos": int(pos) + 1, "name": name, "color": "group", "showInStandby": True,
                            "showInPrinting": True, "showInPause": True})
        placed.add(name.upper())
        added += 1
    if force:
        for gid in [i for i, g in groups.items() if label(g).lower() in ours and not items(g)]:
            del groups[gid]
    return cur, added, removed


def merge_fluidd(cur, src, plan, loaded, known, force, first):
    if not isinstance(cur, dict):
        cur = {}
    for key in ("stored", "categories", "expanded"):
        if not isinstance(cur.get(key), list):
            cur[key] = []
    ours, alive = managed_names(plan, force), {n.upper() for n in loaded}

    def text(d, key):
        return d[key] if isinstance(d, dict) and isinstance(d.get(key), str) else ""
    cat_name = {text(c, "id"): text(c, "name") for c in cur["categories"]}
    if not any(text(m, "categoryId") in cat_name for m in cur["stored"]):
        known = set()
    added = removed = 0
    keep, touched = [], set()
    for m in cur["stored"]:
        cid = text(m, "categoryId")
        if text(m, "name").upper() not in alive:
            removed += 1
            touched.add(cid)
        elif force and cid in cat_name and cat_name[cid].lower() in ours:
            touched.add(cid)
        else:
            keep.append(m)
    cur["stored"] = keep
    for name, cat, entry in plan:
        old = next((m for m in cur["stored"] if text(m, "name").upper() == name.upper()), None)
        if old is not None and text(old, "categoryId") in cat_name:
            continue
        if not force and name.upper() in known:
            continue
        c = next((c for c in cur["categories"] if text(c, "name").lower() == cat.lower()), None)
        if c is None:
            cid = text(entry, "categoryId")
            c = {"id": cid if cid and cid not in cat_name else str(uuid.uuid4()), "name": cat}
            cur["categories"].append(c)
            cur["expanded"].append(len(cur["categories"]))
            cat_name[c["id"]] = cat
        if old is not None:
            old["categoryId"] = c["id"]
        else:
            m = copy.deepcopy(entry) if entry else {"alias": "", "visible": True, "disabledWhilePrinting": True, "color": ""}
            m["name"], m["categoryId"] = name, c["id"]
            cur["stored"].append(m)
        added += 1
    used = {text(m, "categoryId") for m in cur["stored"]}
    cur["categories"] = [c for c in cur["categories"] if text(c, "id") not in touched or text(c, "id") in used]
    return cur, added, removed


MERGE = {"fluidd": merge_fluidd, "mainsail": merge_mainsail}


# ---------------------------------------------------------------- import
def load_source(path):
    if path is None:
        return {"stored": [], "categories": []}
    with open(path, encoding="utf-8") as f:
        src = json.load(f)
    if not isinstance(src, dict) or not isinstance(src.get("stored"), list) or not isinstance(src.get("categories"), list):
        raise ValueError("Invalid Fluidd macros.json structure")
    return src


def backup(ns, value):
    if value is None:
        return
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, "macros_backup_%s_%d.json" % (ns, time.time_ns()))
    with open(path, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def read_known(target):
    try:
        with open(os.path.join(DATA_DIR, "placed-%s.txt" % target), encoding="utf-8") as f:
            return set(f.read().split())
    except OSError:
        return None


def write_known(target, plan):
    path = os.path.join(DATA_DIR, "placed-%s.txt" % target)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write("".join("%s\n" % n.upper() for n, _, _ in plan))
    os.replace(path + ".tmp", path)


def db_read(ns):
    """Current value, or None only when Moonraker says the key does not exist (any other failure raises)."""
    try:
        return http("GET", "/server/database/item?namespace=%s&key=macros" % ns)[1]["result"]["value"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError("Moonraker database GET %s failed (HTTP %d)" % (ns, exc.code))
    except Exception as exc:
        raise RuntimeError("Moonraker database GET %s failed (%s)" % (ns, exc))


def import_target(target, src, loaded, plan, known, force):
    before = db_read(target)
    after, added, removed = MERGE[target](copy.deepcopy(before), src, plan, loaded, known or set(), force, known is None)
    if after == before:
        return "%s: nothing to change" % target
    backup(target, before)
    db_post(target, "macros", after)
    return "%s: %d macros added, %d removed%s" % (target, added, removed, " (rebuilt)" if force else "")


def show_plan(plan):
    cats = {}
    for n, c, _ in plan:
        cats.setdefault(c, []).append(n)
    for c in cats:
        print("%s (%d): %s" % (c, len(cats[c]), " ".join(cats[c])))
    print("Total: %d macros in %d groups" % (len(plan), len(cats)))


def rebuilt_file(target):
    return os.path.join(DATA_DIR, "rebuilt-%s.txt" % target)


def must_rebuild(target):
    """The groups here are of a version that made them in another way."""
    try:
        with open(rebuilt_file(target), encoding="utf-8") as f:
            return f.read().strip() != REBUILD
    except OSError:
        return True


# ---------------------------------------------------------------- daemon
def force_file(target):
    return os.path.join(TMP_DIR, "opencreator-macro-importer-force-%s" % target)


def stamp(path):
    try:
        st = os.stat(path) if path else None
    except OSError:
        st = None
    return (st.st_ino, st.st_mtime_ns, st.st_size) if st else None


class Monitor:
    """tick() costs a few stat() calls. Configs and Moonraker are read only after a trigger: Klipper (re)started,
    macros.json changed, force requested, or the monitor itself just started."""

    def __init__(self):
        self.last = None
        self.todo = set()
        self.note = None

    def say_once(self, msg):
        if msg != self.note:
            log(msg)
        self.note = msg

    def tick(self):
        targets = [t for t in TARGETS if web_dir(t)]
        source = find_source()
        now = (stamp(klippy_socket()), source, stamp(source))
        forced = {t for t in targets if os.path.exists(force_file(t))}
        if now != self.last:
            self.last = now
            self.todo = set(targets)
            self.note = None
        self.todo |= forced
        if not self.todo or now[0] is None:      # no socket: Klipper is not running here
            return
        state = klippy_state()
        if state in ("error", "shutdown"):       # only a restart gets out of these: wait for the next socket
            self.say_once("Klipper is in %s state; waiting for its next start." % state)
            self.todo = set()
            return
        if state != "ready":
            return
        try:
            src, loaded = load_source(source), loaded_macros()
            plan = make_plan(src, loaded)
        except Exception as exc:
            self.say_once("ERROR: %s; will retry." % exc)
            return
        for t in sorted(self.todo):
            try:
                known = read_known(t)
                again = t in forced or (known is not None and must_rebuild(t))
                log(import_target(t, src, loaded, plan, known, again))
                write_known(t, plan)
                with open(rebuilt_file(t), "w", encoding="utf-8") as f:
                    f.write(REBUILD + "\n")
            except Exception as exc:
                self.say_once("ERROR: %s; will retry." % exc)
                continue
            if t in forced:
                os.unlink(force_file(t))
            self.todo.discard(t)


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
    log("Monitor started; waiting for Klipper starts on %s" % klippy_socket())
    mon = Monitor()
    while not stop:
        mon.tick()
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
            src, loaded = load_source(argv[2]), loaded_macros()
            print(import_target(argv[3], src, loaded, make_plan(src, loaded), None, False))
        except Exception as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1
        return 0
    if cmd == "plan" and len(argv) <= 3:
        try:
            show_plan(make_plan(load_source(argv[2] if len(argv) == 3 else find_source()), loaded_macros()))
        except Exception as exc:
            print("ERROR: %s" % exc, file=sys.stderr)
            return 1
        return 0
    if cmd == "force":
        for t in TARGETS:
            if web_dir(t):
                open(force_file(t), "w").close()
                print("Rebuild requested for %s." % t)
        return 0
    if cmd == "where":
        print("moonraker :", MOONRAKER)
        print("source    :", find_source() or "none, optional (looked in: %s)" % ", ".join(SOURCE_CANDIDATES))
        print("config dir:", CONFIG_DIR)
        sock = klippy_socket()
        print("klippy    :", sock, "" if os.path.exists(sock) else "(NOT FOUND)")
        for t in TARGETS:
            print("%-10s:" % t, web_dir(t) or "not installed")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
