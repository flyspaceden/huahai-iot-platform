"""Verify current pilot latest value via authenticated admin and public read API."""
import http.cookiejar
import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import re
import urllib.request

origin = 'https://iot-admin.huahainongke.com'
book = (Path(__file__).resolve().parents[2] / '华海物联网密码本.md').read_text()
section = book.split('### 管理后台登录凭据', 1)[1].split('## 5.', 1)[0]
def field(name):
    return re.search(r'^- '+name+r'[：:]\s*(.+)$', section, re.M).group(1).strip().strip('`* ')
opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf = None
def api(path, body=None):
    headers = {'Origin':origin, 'Content-Type':'application/json'}
    if csrf:
        headers['X-CSRF-Token']=csrf
    request=urllib.request.Request(origin+'/api/iot/admin/v1'+path,headers=headers,
                                   data=None if body is None else json.dumps(body).encode())
    with opener.open(request,timeout=20) as response:
        assert not response.headers.get('X-Next-Cursor'), 'Explicit pagination needed'
        return json.load(response)['data']
try:
    csrf=api('/auth/login',{'login_name':field('登录账号'),'password':field('登录密码')})['csrf_token']
    stations=api('/stations?limit=200')
    station=next(row for row in stations if row['station_code']=='pilot-ed1-station-001')
    rows=api('/telemetry/latest?limit=200')
    rows=[r for r in rows if r['station_id']==station['station_id']]
    with urllib.request.urlopen('https://huahainongke.com/api/iot/v1/stations/pilot-ed1-station-001/latest',timeout=15) as response:
        public=json.load(response)
    assert rows and len(rows)==len(public)
    for r in rows:
        p=next(p for p in public if p['code']==r['metric_code'])
        assert Decimal(r['original']['value_text'])==Decimal(p['raw_value'])
        assert int(datetime.fromisoformat(r['observed_at']).timestamp())==p['timestamp']
        assert r['original']['source_type']==p['source_type']=='TEST_GENERATOR'
        assert r['tdengine_queried'] is True
    print('PILOT_ADMIN_SCREEN_MATCH',len(rows), 'station='+station['station_code'])
finally:
    if csrf:
        api('/auth/logout',{})
