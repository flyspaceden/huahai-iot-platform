"""Loopback-only UI preview: live read APIs plus explicitly local test fixtures."""
import json
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
from urllib.error import HTTPError

from huahai_iot.demo_capabilities import STATIONS, build_snapshots
from huahai_iot.demo_generator import MULTI_SITE_CODES

SCREEN = Path(__file__).resolve().parents[2] / '智慧农业大屏V2'


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(SCREEN), **kwargs)

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith('/api/iot/v1/'):
            return super().do_GET()
        if path.endswith('/stream'):
            self.send_error(404)
            return
        try:
            with urlopen('https://huahainongke.com' + self.path, timeout=15) as response:
                data = json.load(response)
            if path == '/api/iot/v1/stations':
                for station in data:
                    node = station['station_id']
                    station['demo_capabilities'] = build_snapshots(node, int(time.time()), set(MULTI_SITE_CODES[node])) if node in STATIONS else []
            body = json.dumps(data, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header('Content-Type','application/json; charset=utf-8')
            self.send_header('Content-Length',str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except HTTPError as exc:
            self.send_error(exc.code)

    def log_message(self, *args):
        pass


ThreadingHTTPServer(('127.0.0.1', 8978), Handler).serve_forever()
