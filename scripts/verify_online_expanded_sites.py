"""Read-only live admin/screen comparison; use and close our own login session."""
import http.cookiejar
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
import urllib.request

from huahai_iot.demo_generator import MULTI_SITE_CODES

ORIGIN = 'https://iot-admin.huahainongke.com'
BASE = ORIGIN + '/api/iot/admin/v1'
book = (Path(__file__).resolve().parents[2] / '华海物联网密码本.md').read_text()
section = book.split('### 管理后台登录凭据', 1)[1].split('## 5.', 1)[0]


def field(name):
    match = re.search(r'^- ' + name + r'[：:]\s*(.+)$', section, re.M)
    if not match:
        raise RuntimeError('Missing credential field: ' + name)
    return match.group(1).strip().strip('`* ')


opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf = None


def api(path, body=None):
    headers = {'Origin': ORIGIN, 'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    if csrf:
        headers['X-CSRF-Token'] = csrf
    req = urllib.request.Request(BASE + path, headers=headers,
                                 data=None if body is None else json.dumps(body).encode())
    with opener.open(req, timeout=25) as response:
        data = json.load(response)['data']
        assert not response.headers.get('X-Next-Cursor'), 'Unexpected pagination: add cursor handling'
        return data


try:
    login = api('/auth/login', {'login_name': field('登录账号'), 'password': field('登录密码')})
    csrf = login['csrf_token']
    stations = api('/stations?limit=200')
    sensors = api('/sensors?limit=200')
    latest = api('/telemetry/latest?limit=200')
    ids = {row['station_code']: row['station_id'] for row in stations}
    sensor_ids = {row['sensor_id'] for row in sensors}
    assert len(stations) == 10 and len(latest) == 124
    counts = {}
    for node, configured in MULTI_SITE_CODES.items():
        admin = {row['metric_code']: row for row in latest if row['station_id'] == ids[node]}
        with urllib.request.urlopen('https://huahainongke.com/api/iot/v1/stations/' + node + '/latest', timeout=20) as response:
            public = {row['code']: row for row in json.load(response)}
        assert admin.keys() == public.keys(), (node, 'metric set mismatch')
        if node != 'aquaculture_station_01':
            assert admin.keys() == set(configured)
        for code, row in admin.items():
            assert row['sensor_id'] in sensor_ids and row['tdengine_queried'] is True
            assert row['original']['source_type'] == public[code]['source_type'] == 'TEST_GENERATOR'
            assert int(datetime.fromisoformat(row['observed_at']).timestamp()) == public[code]['timestamp'], (node, code, 'timestamp mismatch')
            assert Decimal(row['original']['value_text']) == Decimal(str(public[code]['raw_value'])), (node, code, 'value mismatch')
        counts[node] = len(admin)
    print('ONLINE_EXACT_MATCH', json.dumps(counts, ensure_ascii=False))
    print('stations=10 sensors=' + str(len(sensors)) + ' readings=124 matched=124')
finally:
    if csrf:
        api('/auth/logout', {})
