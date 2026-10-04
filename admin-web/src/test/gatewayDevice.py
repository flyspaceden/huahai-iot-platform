"""Hermetic raw-REPL device simulator: execute the installer's actual Python commands."""
import contextlib
import io
import json
import os as real_os
import sys
import types
from pathlib import Path

root=Path(sys.argv[1])
state={'fault':'','free_bytes':1000000,'events':[]}
def mapped(path):
    parts=str(path).lstrip('/').split('/')
    if '..' in parts:raise OSError('path invalid')
    return root.joinpath(*parts)
def exists(path):return mapped(path).exists()
def rename(a,b):
    state['events'].append({'to':b,'main_exists':exists('/main.py')})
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
        return self.f.write(data)
fake=types.ModuleType('os')
fake.stat=lambda p:real_os.stat(mapped(p))
fake.statvfs=lambda p:(4096,4096,10000,state['free_bytes']//4096,0)
fake.mkdir=lambda p:real_os.mkdir(mapped(p))
fake.rename=rename
fake.sync=lambda:None
fake.uname=lambda:types.SimpleNamespace(machine='HaaS506-ED1 module V2.1.6 with ESP32S3')
sys.modules['os']=fake
machine=types.ModuleType('machine');machine.unique_id=lambda:bytes.fromhex('aabbccddeeff');sys.modules['machine']=machine
namespace={'open':lambda path,mode='r':File(path,mode)}
for line in sys.stdin:
    request=json.loads(line)
    if 'state' in request:
        state.update(request['state']);result={'out':'','error':''}
    elif 'inspect' in request:
        result={'out':json.dumps({'files':{str(p.relative_to(root)):p.read_bytes().hex() for p in root.rglob('*') if p.is_file()},'events':state['events']}),'error':''}
    else:
        out,err=io.StringIO(),''
        try:
            with contextlib.redirect_stdout(out):exec(request['code'],namespace)
        except Exception:err='device command failed'
        result={'out':out.getvalue(),'error':err}
    print(json.dumps(result),flush=True)
