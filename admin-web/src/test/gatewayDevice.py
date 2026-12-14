"""Hermetic raw-REPL device simulator: execute the installer's actual Python commands."""
import contextlib
import io
import json
import os as real_os
import sys
import types
from pathlib import Path

root=Path(sys.argv[1])
MODEL=sys.argv[2] if len(sys.argv)>2 else 'ED1'
MACHINES={'ED1':'HaaS506-ED1 module V2.1.6 with ESP32S3','ED2':'HaaS506-ED2 module V0.1.1 NONE with ESP32S31'}
class PowerCut(BaseException):
    """真断电：盒子上的 except / 清理代码都来不及执行。"""
# wifi：盒子周围唯一的 WiFi；network：脚本有没有碰过 network 模块
state={'fault':'','free_bytes':7800000 if MODEL=='ED2' else 1000000,'machine':MACHINES[MODEL],'mac':'0211223344a5',
       'wifi':{'ssid':'','password':''},'wrong_status':202,'log':False,'glue':False,'cut':False,'events':[],'network':[]}
LOG='W (812) wifi:state: auth -> init (b0)'
def mapped(path):
    parts=str(path).lstrip('/').split('/')
    if '..' in parts:raise OSError('path invalid')
    return root.joinpath(*parts)
def exists(path):return mapped(path).exists()
def rename(a,b):
    state['events'].append({'to':b,'main_exists':exists('/main.py')})
    if state['fault']=='power-cut-rename':raise PowerCut()
    if state['fault']=='main-switch' and b=='/main.py':
        raise OSError('simulated power interruption')
    return real_os.rename(mapped(a),mapped(b))
class File:
    def __init__(self,path,mode):
        self.path=path;self.f=open(mapped(path),mode)
    def __enter__(self):return self
    def __exit__(self,*args):return self.f.__exit__(*args)
    def __iter__(self):return iter(self.f)
    def __getattr__(self,name):return getattr(self.f,name)
    def write(self,data):
        if state['fault']=='marker-write' and self.path.endswith('.tmp'):
            self.f.write(data[:len(data)//2]);self.f.flush()
            raise OSError('simulated power interruption')
        if state['fault']=='power-cut-write' and self.path.endswith('.tmp'):
            self.f.write(data[:len(data)//2]);self.f.flush()
            raise PowerCut()
        return self.f.write(data)
fake=types.ModuleType('os')
fake.stat=lambda p:real_os.stat(mapped(p))
fake.statvfs=lambda p:(4096,4096,10000,state['free_bytes']//4096,0)
fake.mkdir=lambda p:real_os.mkdir(mapped(p))
fake.rename=rename
fake.remove=lambda p:real_os.remove(mapped(p))
fake.sync=lambda:None
fake.uname=lambda:types.SimpleNamespace(machine=state['machine'])
sys.modules['os']=fake
machine=types.ModuleType('machine');machine.unique_id=lambda:bytes.fromhex('aabbccddeeff');sys.modules['machine']=machine
class WLAN:
    on=False;linked=False;code=1000
    def __init__(self,interface):state['network'].append('WLAN')
    def active(self,value=None):
        if value is None:return WLAN.on
        WLAN.on=value
        if state['log']:print(LOG)
    def config(self,name=None,**values):
        if name=='mac':
            if not WLAN.on:raise OSError('interface off')
            return bytes.fromhex(state['mac'])
        state['network'].extend(values)
    def scan(self):
        state['network'].append('scan')
        if state['fault']=='scan-fails':raise OSError('Wifi Internal State Error')
        return [(b'neighbour',b'',1,-70,3,0),(state['wifi']['ssid'].encode(),b'',6,-50,3,0)]
    def connect(self,ssid,password):
        state['network'].append('connect')
        WLAN.linked=(ssid,password)==(state['wifi']['ssid'],state['wifi']['password']) and state['fault']!='no-ip'
        WLAN.code=1010 if WLAN.linked else 1001 if state['fault']=='no-ip' else state['wrong_status']
    def status(self):return WLAN.code
    def isconnected(self):return WLAN.linked
    def disconnect(self):
        state['network'].append('disconnect');WLAN.linked=False
network=types.ModuleType('network');network.STA_IF=0;network.WLAN=WLAN
network.STAT_CONNECTING=1001;network.STAT_GOT_IP=1010;network.STAT_WRONG_PASSWORD=202;network.STAT_NO_AP_FOUND=201
sys.modules['network']=network
# 盒子的 time：等待不真的等，只拨快时钟
clock=types.ModuleType('time');clock.now=0
clock.ticks_ms=lambda:clock.now
clock.ticks_diff=lambda a,b:a-b
def sleep_ms(n):clock.now+=n
clock.sleep_ms=sleep_ms
sys.modules['time']=clock
namespace={'open':lambda path,mode='r':File(path,mode)}
for line in sys.stdin:
    request=json.loads(line)
    if 'state' in request:
        state.update(request['state']);result={'out':'','error':''}
    elif 'inspect' in request:
        result={'out':json.dumps({'files':{str(p.relative_to(root)):p.read_bytes().hex() for p in root.rglob('*') if p.is_file()},'events':state['events'],'network':state['network']}),'error':''}
    else:
        out,err=io.StringIO(),''
        try:
            with contextlib.redirect_stdout(out):exec(request['code'],namespace)
        except (Exception,PowerCut):err='device command failed'
        # 开着无线时厂家系统的日志随时混进同一个串口
        if state['log'] and WLAN.on:err+=LOG+'\r\n';print(LOG,file=out)
        text=out.getvalue()
        # glue：日志抢在换行之前，直接粘在结果后面；cut：结果只出来一部分
        if state['glue'] and WLAN.on:text=text.rstrip('\n')+LOG+'\r\n'
        if state['cut']:text=text.rstrip()[:-9]
        result={'out':text,'error':err}
    print(json.dumps(result),flush=True)
