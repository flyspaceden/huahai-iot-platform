"""Verify authenticated admin and public station snapshots are identical."""
import http.cookiejar
import json
from pathlib import Path
import re
import urllib.request

from huahai_iot.demo_capabilities import CATEGORIES, STATIONS

ORIGIN='https://iot-admin.huahainongke.com'
BASE=ORIGIN+'/api/iot/admin/v1'
section=(Path(__file__).resolve().parents[2]/'华海物联网密码本.md').read_text().split('### 管理后台登录凭据')[1].split('## 5.')[0]
def credential(name):
    return re.search(r'^- '+name+r'[：:]\s*(.+)$',section,re.M).group(1).strip().strip('`* ')
opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
csrf=None
def admin(path,body=None):
    headers={'Origin':ORIGIN,'Accept':'application/json'}
    if body is not None: headers['Content-Type']='application/json'
    if csrf: headers['X-CSRF-Token']=csrf
    request=urllib.request.Request(BASE+path,headers=headers,data=None if body is None else json.dumps(body).encode())
    with opener.open(request,timeout=25) as response:
        return json.load(response)['data']
try:
    csrf=admin('/auth/login',{'login_name':credential('登录账号'),'password':credential('登录密码')})['csrf_token']
    private={row['station_code']:row for row in admin('/stations?limit=200')}
    with urllib.request.urlopen('https://huahainongke.com/api/iot/v1/stations',timeout=25) as response:
        public={row['station_id']:row for row in json.load(response)}
    for node in STATIONS:
        a=private[node]['demo_capabilities']; b=public[node]['demo_capabilities']
        assert len(a)==8 and a==b, node
        assert {row['category'] for row in a}==set(CATEGORIES)
        for row in a:
            assert row['fields'] and row['source_type']=='TEST_GENERATOR' and row['scenario_only'] is True
            assert all(field['value'] is None if 'protocol_code' in field else isinstance(field['value'],(int,float)) for field in row['fields'])
        print(node, '8 categories identical; independent fields persisted and protocol references preserved')
    assert all(not row.get('demo_capabilities') for node,row in private.items() if node not in STATIONS)
    print('CAPABILITIES_MATCHED_24_OF_24')
finally:
    if csrf: admin('/auth/logout',{})
