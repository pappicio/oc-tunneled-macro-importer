#!/usr/bin/env python3
"""End-to-end tests on a fake Moonraker. Usage: python3 -I tests/run.py COMMAND [ARGS...]   (the importer to test)"""
import json, os, shutil, socket, subprocess, sys, tempfile, time

HERE = os.path.dirname(os.path.abspath(__file__))
CMD, PORT, bad = sys.argv[1:], 17127, 0
W = tempfile.mkdtemp()
P = lambda *a: os.path.join(W, *a)
for d in ('cfg/plugins', 'cfg/notifier', 'data', 'tmp', 'fluidd', 'mainsail'): os.makedirs(P(d))
def put(name, text):
    with open(P(name), 'w') as f: f.write(text)
def db():
    with open(P('db.json')) as f: return json.load(f)
def check(name, ok, info=''):
    global bad
    print(('PASS ' if ok else 'FAIL ') + name, '' if ok else info); bad += not ok
env = dict(os.environ, MI_PORT=str(PORT), MI_MOONRAKER_URL='http://127.0.0.1:%d' % PORT, MI_SOURCE=P('source.json'), MI_UDS=P('uds'),
           MI_CONFIG_DIR=P('cfg'), MI_DATA_DIR=P('data'), MI_BACKUP_DIR=P('backups'), MI_TMP_DIR=P('tmp'),
           MI_FLUIDD_DIR=P('fluidd'), MI_MAINSAIL_DIR=P('mainsail'), MI_INTERVAL='1')
def run(*a): return subprocess.run(CMD + list(a), env=env, capture_output=True, text=True, timeout=30)
def groups():
    return {g['name']: [m['name'] for m in g['macros']] for g in db()['mainsail']['macros']['macrogroups'].values()}
def fluidd():
    d = db()['fluidd']['macros']; c = {x['id']: x['name'] for x in d['categories']}
    return {m['name']: c.get(m['categoryId']) for m in d['stored']}
def requests():
    try:
        with open(P('requests')) as f: return f.read()
    except OSError: return ''
def restart():
    """Klipper recreates its socket at every start"""
    if os.path.exists(P('uds')): os.unlink(P('uds'))
    s = socket.socket(socket.AF_UNIX); s.bind(P('uds')); s.close()
def macro(*names): return ''.join('[gcode_macro %s]\ngcode:\n  M117 [x]\n' % n for n in names)

put('cfg/printer.cfg', '[include printer.base.cfg]\n[include plugins/*.cfg]  # comment ]\n#[include unlinked.cfg]\n[include my-printer.cfg]\n#*# [gcode_macro SAVED]\n')
put('cfg/printer.base.cfg', '[include printer.cfg]\n' + macro('PAUSE', 'M106', '_HIDDEN', 'C5_MISC_PURGE_LINE_ON', 'JSON_ONE', 'OC_UPDATE'))
put('cfg/plugins/_oc-plugins.cfg', macro('OC_PLUGINS'))
put('cfg/plugins/n.cfg', '[include ../notifier/notifier.cf[g]]\n')
put('cfg/notifier/notifier.cfg', macro('TELL_ME'))
put('cfg/my-printer.cfg', macro('WLED_BRIGHT', 'WLED_TOGGLE', 'WLED_SCENE', 'LONELY'))
put('cfg/unlinked.cfg', macro('GHOST'))
loaded = ['PAUSE', 'M106', '_HIDDEN', 'C5_MISC_PURGE_LINE_ON', 'JSON_ONE', 'OC_UPDATE', 'OC_PLUGINS', 'TELL_ME', 'WLED_BRIGHT', 'WLED_TOGGLE', 'WLED_SCENE', 'LONELY']
put('objects', '\n'.join(loaded)); put('state', 'ready')
SRC = {'stored': [{'name': 'json_one', 'alias': 'One', 'visible': True, 'disabledWhilePrinting': False, 'color': '', 'categoryId': 'c1'},
                  {'name': 'NOT_LOADED', 'alias': '', 'visible': True, 'disabledWhilePrinting': False, 'color': '', 'categoryId': 'c1'}],
       'categories': [{'id': 'c1', 'name': 'Mine'}], 'expanded': [1]}
put('source.json', json.dumps(SRC))
put('db.json', json.dumps({'mainsail': {'macros': {'mode': 'simple', 'macrogroups': {
    'u1': {'name': 'My own', 'color': 'red', 'macros': [{'pos': 7, 'name': 'LONELY', 'color': 'green'}]},
    'u2': {'name': 'Non categorizzate', 'macros': [{'pos': 1, 'name': 'M106'}, {'pos': 2, 'name': 'OC_UPDATE'}]}}}}}))
fake = subprocess.Popen([sys.executable, '-I', os.path.join(HERE, 'fake_moonraker.py'), str(PORT), W, 'chunked'])
time.sleep(.8)
mon = None
try:
    want = {'Mine': ['JSON_ONE'], 'On / Off': ['C5_MISC_PURGE_LINE_ON'], 'Print': ['PAUSE'], 'WLED': ['WLED_BRIGHT', 'WLED_SCENE', 'WLED_TOGGLE'],
            'My Printer': ['LONELY'], 'Base': ['OC_UPDATE'], 'OC Plugins': ['OC_PLUGINS'], 'Notifier': ['TELL_ME']}
    r = run('plan'); got = {}
    for line in r.stdout.splitlines():
        if ' (' in line and '): ' in line: got[line.split(' (')[0]] = line.split('): ')[1].split()
    check('plan: json, rules, family, file, nested/glob includes', got == want, r.stdout + r.stderr)
    check('plan writes nothing', 'POST' not in requests())
    put('bad.json', '{"x":1}'); check('invalid json rejected', run('import', P('bad.json'), 'fluidd').returncode == 1)

    log = open(P('log'), 'w')
    mon = subprocess.Popen(CMD + ['daemon'], env=env, stdout=log, stderr=log)
    time.sleep(2.5); check('no Klipper socket: Moonraker left alone', requests().count('printer/info') == 0)
    put('state', 'startup'); restart(); time.sleep(2.5); check('waits while Klipper starts', 'POST' not in requests())
    put('state', 'dbfail'); time.sleep(2.5); check('database error: nothing written', 'POST' not in requests())
    put('state', 'ready'); time.sleep(2.5); g = groups()
    check('mainsail: user group kept as is', db()['mainsail']['macros']['macrogroups']['u1']['macros'] == [{'pos': 7, 'name': 'LONELY', 'color': 'green'}])
    check('mainsail: old orphans redistributed, commands and hidden out', 'Non categorizzate' not in g and g.get('Base') == ['OC_UPDATE'] and not any(n in v for v in g.values() for n in ('M106', '_HIDDEN', 'GHOST', 'NOT_LOADED')), g)
    f = fluidd(); check('fluidd: one category per macro', f.get('JSON_ONE') == 'Mine' and f.get('LONELY') == 'My Printer' and len(f) == 10, f)
    check('fluidd: alias from the json', any(m['alias'] == 'One' for m in db()['fluidd']['macros']['stored']))
    n = requests(); time.sleep(3); check('idle: zero requests', requests() == n)

    # the user moves PAUSE, deletes WLED_SCENE; then a macro is added and one removed, Klipper restarts
    d = db(); gs = d['mainsail']['macros']['macrogroups']
    for x in gs.values(): x['macros'] = [m for m in x['macros'] if m['name'] not in ('PAUSE', 'WLED_SCENE')]
    gs['u1']['macros'].append({'pos': 1, 'name': 'PAUSE', 'color': 'blue'}); put('db.json', json.dumps(d))
    put('objects', '\n'.join([x for x in loaded if x != 'TELL_ME'] + ['RESUME'])); n = requests()
    time.sleep(2); check('new cfg but no restart: nothing happens', requests() == n)
    restart(); time.sleep(2.5); g = groups()
    check('restart: new macro added, gone macro removed', g['Print'] == ['RESUME'] and 'Notifier' not in g, g)
    check('restart: user changes kept', 'PAUSE' in g['My own'] and 'WLED_SCENE' not in g['WLED'], g)
    n = requests().count('POST'); restart(); time.sleep(2.5); check('restart without changes: nothing written', requests().count('POST') == n)
    SRC['stored'].append(dict(SRC['stored'][0], name='LATE')); put('objects', '\n'.join(loaded + ['RESUME', 'LATE'])); put('source.json', json.dumps(SRC))
    time.sleep(2.5); check('macros.json changed: same round', 'LATE' in groups()['Mine'], groups())
    put('state', 'error'); restart(); time.sleep(2.5); n = requests(); time.sleep(2.5); check('config error: sleeps until the next start', requests() == n)
    put('state', 'ready'); restart(); time.sleep(2.5)
    for t in ('fluidd', 'mainsail'): put('tmp/opencreator-macro-importer-force-' + t, '')
    time.sleep(2.5); g = groups()
    check('force: groups rebuilt, own group kept', 'WLED_SCENE' in g['WLED'] and 'PAUSE' in g['My own'] and not os.listdir(P('tmp')) or
          'WLED_SCENE' in g['WLED'] and not [x for x in os.listdir(P('tmp')) if 'force' in x], g)
    check('backups written', len(os.listdir(P('backups'))) >= 2)
    mon.terminate(); check('stops on SIGTERM', mon.wait(5) == 0); mon = None
    os.unlink(P('source.json')); check('works without macros.json', 'JSON_ONE' in run('plan').stdout)

    # the files of the plugins: a group for each one, linked files too; the switches in System
    os.makedirs(P('repo')); os.makedirs(P('cfg/api-server')); os.makedirs(P('cfg/mode-monitor'))
    put('repo/wled.cfg', macro('LIGHT_ON', 'WLED_PRINT_NOW')); os.symlink(P('repo/wled.cfg'), P('cfg/plugins/oc-tunneled-wled.cfg'))
    put('repo/index.cfg', '[include api-server/*.cfg]\n[include mode-monitor/*.cfg]\n'); put('cfg/printer.cfg', open(P('cfg/printer.cfg')).read() + '[include all.cfg]\n')
    os.symlink(P('repo/index.cfg'), P('cfg/all.cfg'))
    put('cfg/api-server/api-server.cfg', macro('TUNNELED_MODE')); put('cfg/api-server/oc-midi.cfg', macro('PLAY_SONG', 'STOP_ALL'))
    put('cfg/mode-monitor/mode-monitor.cfg', macro('SOC_MODE', 'SCREEN_HAPPY', 'MONITOR_HELLO'))
    extra = ['LIGHT_ON', 'WLED_PRINT_NOW', 'TUNNELED_MODE', 'PLAY_SONG', 'STOP_ALL', 'SOC_MODE', 'SCREEN_HAPPY', 'MONITOR_HELLO']
    put('objects', '\n'.join(loaded + extra)); got = {}
    for line in run('plan').stdout.splitlines():
        if '): ' in line: got[line.split(' (')[0]] = line.split('): ')[1].split()
    check('plugins: a group with the name of the plugin', got.get('MIDI') == ['PLAY_SONG', 'STOP_ALL'] and got.get('Mode Monitor') == ['MONITOR_HELLO']
          and {'LIGHT_ON', 'WLED_PRINT_NOW'} <= set(got.get('WLED', [])), got)
    check('switches in System', got.get('System') == ['SCREEN_HAPPY', 'SOC_MODE', 'TUNNELED_MODE'], got)

    # update from 1.2: the automatic groups again from scratch, once; then only additions
    def old(names): return {'color': 'x', 'macros': [{'pos': i, 'name': n} for i, n in enumerate(names)]}
    put('db.json', json.dumps({'mainsail': {'macros': {'mode': 'expert', 'macrogroups': {
        'a': dict(old(['PAUSE', 'WLED_PRINT_NOW']), name='Print'), 'b': dict(old(['LIGHT_ON', 'PLAY_SONG', 'SOC_MODE']), name='My Printer'),
        'c': dict(old(['MONITOR_HELLO']), name='Monitor'), 'd': dict(old(['LONELY']), name='My own')}}}, 'fluidd': {'macros': {
        'stored': [{'name': 'PLAY_SONG', 'categoryId': 'k'}, {'name': 'LONELY', 'categoryId': 'z'}], 'expanded': [], 'categories': [{'id': 'k', 'name': 'My Printer'}, {'id': 'z', 'name': 'My own'}]}}}))
    for t in ('fluidd', 'mainsail'):
        put('data/placed-%s.txt' % t, '\n'.join(loaded + extra))
        if os.path.exists(P('data/rebuilt-%s.txt' % t)): os.unlink(P('data/rebuilt-%s.txt' % t))
    restart(); mon = subprocess.Popen(CMD + ['daemon'], env=env, stdout=log, stderr=log); time.sleep(3); g = groups(); f = fluidd()
    check('update: all in the new groups, own group kept', g.get('My own') == ['LONELY'] and 'Monitor' not in g and 'My Printer' not in g
          and g.get('MIDI') == ['PLAY_SONG', 'STOP_ALL'] and 'WLED_PRINT_NOW' in g['WLED'] and g['Print'] == ['PAUSE'], g)
    check('update: fluidd too', f.get('PLAY_SONG') == 'MIDI' and f.get('LONELY') == 'My own' and f.get('SOC_MODE') == 'System', f)
    check('no macro twice', len(sum(g.values(), [])) == len(set(sum(g.values(), []))), g)
    d = db(); gs = d['mainsail']['macros']['macrogroups']
    for x in gs.values(): x['macros'] = [m for m in x['macros'] if m['name'] != 'PLAY_SONG']
    next(x for x in gs.values() if x['name'] == 'My own')['macros'].append({'pos': 9, 'name': 'PLAY_SONG'}); put('db.json', json.dumps(d))
    put('cfg/api-server/oc-midi.cfg', macro('PLAY_SONG', 'STOP_ALL', 'NEW_SONG')); put('objects', '\n'.join(loaded + extra + ['NEW_SONG']))
    restart(); time.sleep(2.5); g = groups()
    check('after it, only additions', g['MIDI'] == ['STOP_ALL', 'NEW_SONG'] and 'PLAY_SONG' in g['My own'], g)
finally:
    if bad: print(open(P('log')).read())
    if mon: mon.kill()
    fake.kill(); shutil.rmtree(W)
print('ALL OK' if not bad else '%d FAILURES' % bad); sys.exit(bad > 0)
