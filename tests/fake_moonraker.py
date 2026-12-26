#!/usr/bin/env python3
"""Fake Moonraker. Usage: fake_moonraker.py PORT DIR [chunked]
DIR/objects: loaded macros, one per line. DIR/state: Klipper state. DIR/db.json: database. DIR/requests: request log."""
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

PORT, DIR, CHUNKED = int(sys.argv[1]), sys.argv[2], 'chunked' in sys.argv[3:]
def rd(n):
    with open(os.path.join(DIR, n), encoding='utf-8') as f: return f.read()

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
    def out(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code); self.send_header('Content-Type', 'application/json'); self.send_header('Connection', 'close')
        if CHUNKED:
            self.send_header('Transfer-Encoding', 'chunked'); self.end_headers()
            for i in range(0, len(data), 700):
                c = data[i:i+700]; self.wfile.write(b'%x\r\n' % len(c) + c + b'\r\n')
            self.wfile.write(b'0\r\n\r\n')
        else:
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
        self.close_connection = True
    def note(self):
        with open(os.path.join(DIR, 'requests'), 'a') as f: f.write(self.command + ' ' + self.path + '\n')
    def do_GET(self):
        self.note()
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == '/server/database/item':
            if rd('state').strip() == 'dbfail': return self.out(500, {})
            db = json.loads(rd('db.json')); ns, key = q['namespace'][0], q['key'][0]
            if key in db.get(ns, {}): return self.out(200, {'result': {'value': db[ns][key]}})
            return self.out(404, {'error': {'code': 404}})
        if u.path == '/printer/info':
            s = rd('state').strip()
            return self.out(200, {'result': {'state': 'ready' if s == 'dbfail' else s}})
        if u.path == '/printer/objects/list':
            return self.out(200, {'result': {'objects': ['webhooks', 'toolhead'] + ['gcode_macro ' + n for n in rd('objects').split()]}})
        self.out(404, {})
    def do_POST(self):
        self.note()
        b = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        db = json.loads(rd('db.json')); db.setdefault(b['namespace'], {})[b['key']] = b['value']
        with open(os.path.join(DIR, 'db.json'), 'w') as f: json.dump(db, f)
        self.out(200, {'result': {}})

HTTPServer(('127.0.0.1', PORT), H).serve_forever()
