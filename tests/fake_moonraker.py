#!/usr/bin/env python3
"""Minimal fake Moonraker: database items, objects/list, /_dump. Usage: fake_moonraker.py PORT [chunked]"""
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PORT = int(sys.argv[1]); CHUNKED = len(sys.argv) > 2 and sys.argv[2] == 'chunked'
DB = {'mainsail': {'macros': {'mode': 'basic', 'macrogroups': {
        'g-print': {'name': 'Print', 'color': 'info', 'macros': [{'pos': 1, 'name': 'OLD_MACRO'}]},
        'g-orph': {'name': 'Non categorizzate', 'macros': []}}}}}
OBJECTS = ['webhooks', 'toolhead', 'extruder', 'gcode_macro START_PRINT', 'gcode_macro CANCEL_PRINT', 'gcode_macro PAUSE',
           'gcode_macro AFC_HOME', 'gcode_macro _PRIVATE', 'gcode_macro BED_MESH_CALIBRATE', 'gcode_macro NOZZLE_CLEAN',
           'gcode_macro LOAD_FILAMENT', 'gcode_macro MIDI_PLAY', 'gcode_macro NOTIFY_ON', 'gcode_macro CREATOR5_INFO',
           'gcode_macro WEIRD_THING', 'gcode_macro T0', 'gcode_macro ALREADY_THERE', 'gcode_macro C5_DRYER_START', 'gcode_macro Timelapse_Take']

class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *a): pass
    def send_json(self, code, obj):
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Connection', 'close')
        if CHUNKED and code == 200:
            self.send_header('Transfer-Encoding', 'chunked'); self.end_headers()
            for i in range(0, len(data), 7):
                c = data[i:i+7]; self.wfile.write(b'%x\r\n' % len(c) + c + b'\r\n')
            self.wfile.write(b'0\r\n\r\n')
        else:
            self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == '/server/database/item':
            ns, key = q['namespace'][0], q['key'][0]
            if key in DB.get(ns, {}): return self.send_json(200, {'result': {'namespace': ns, 'key': key, 'value': DB[ns][key]}})
            return self.send_json(404, {'error': {'code': 404, 'message': 'not found'}})
        if u.path == '/printer/objects/list': return self.send_json(200, {'result': {'objects': OBJECTS}})
        if u.path == '/_dump': return self.send_json(200, DB)
        self.send_json(404, {})
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
        DB.setdefault(body['namespace'], {})[body['key']] = body['value']
        self.send_json(200, {'result': {'namespace': body['namespace'], 'key': body['key'], 'value': body['value']}})

ThreadingHTTPServer(('127.0.0.1', PORT), H).serve_forever()
