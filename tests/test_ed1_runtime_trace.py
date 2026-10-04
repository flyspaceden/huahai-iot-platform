import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
import sys

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('runtime_trace', ROOT / 'scripts/ed1_v2_runtime_trace.py')
trace = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trace)

def test_traceback_redaction_handles_secrets_split_across_writes():
    messages = []
    writer = trace.RedactedWriter(SimpleNamespace(MQTT_PASSWORD='private-password', CONTROL_KEY_HEX='abcdef-secret-key'), messages.append)
    writer.write('password=private-pa')
    writer.write('ssword; key=abcdef-secret-key\n')
    writer.flush()
    assert messages == ['password=<redacted>; key=<redacted>']

def test_error_output_never_prints_exception_string_arguments():
    assert trace.error_summary(OSError('private-value')) == ('OSError', None)
    assert trace.error_summary(OSError(116)) == ('OSError', 116)
    assert trace.safe_code('private value with spaces') == 'UNCLASSIFIED'

@pytest.mark.parametrize('value,expected', [
    (None, None),
    ('NETWORK_NOT_READY', 'NETWORK_NOT_READY'),
    ('Error116', 'Error116'),
    ('A' * 64, 'A' * 64),
    ('A' * 65, 'UNCLASSIFIED'),
    ('é', 'UNCLASSIFIED'),
    ('１２３', 'UNCLASSIFIED'),
    ('BAD-CODE', 'UNCLASSIFIED'),
    ('BAD\nCODE', 'UNCLASSIFIED'),
    (116, 'UNCLASSIFIED'),
])
def test_safe_code_uses_only_bounded_ascii_tokens(value, expected):
    assert trace.safe_code(value) == expected

def test_safe_code_works_without_micropython_string_classification_methods():
    class RestrictedString(str):
        def __iter__(self):
            for character in super().__iter__():
                yield type(self)(character)
        def isalnum(self):
            raise AttributeError('isalnum is unavailable on this MicroPython firmware')
    value = RestrictedString('NETWORK_NOT_READY')
    assert trace.safe_code(value) == 'NETWORK_NOT_READY'

def test_inspected_factory_reappearing_is_preserved_and_unknown_factory_is_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(trace, 'DEVICE_ROOT', str(tmp_path))
    config = SimpleNamespace(validate=lambda:None,NODE_ID=trace.EXPECTED_NODE,HARDWARE='ED1-V2',VENDOR_FIRMWARE='2.1.6',APP_ROOT=str(tmp_path/'ed1'),NETWORK_MODE='LTE',UPLOAD_ENABLED=True)
    directory = tmp_path/'ed1/vendor-factory-backup-20261004'
    directory.mkdir(parents=True)
    factory = b'inspected factory'
    monkeypatch.setattr(trace, 'EXPECTED_FACTORY', hashlib.sha256(factory).hexdigest())
    (directory/'factory.py.original').write_bytes(factory)
    (tmp_path/'factory.py').write_bytes(factory)
    (tmp_path/'main.py').write_bytes((ROOT/'firmware/ed1_v2/main.py').read_bytes())
    trace.preflight(config)
    assert (tmp_path/'factory.py').read_bytes() == factory
    assert 'TRACE_FACTORY_PRESERVED_NOT_IMPORTED' in capsys.readouterr().out
    (tmp_path/'factory.py').write_bytes(b'unknown factory content')
    with pytest.raises(ValueError, match='TRACE_FACTORY_SOURCE_CHANGED'):
        trace.preflight(config)
    assert 'TRACE_STOP_REASON TRACE_FACTORY_SOURCE_CHANGED' in capsys.readouterr().out
    (tmp_path/'factory.py').unlink()
    trace.preflight(config)

def test_verified_factory_backup_is_still_required(tmp_path, monkeypatch):
    monkeypatch.setattr(trace, 'DEVICE_ROOT', str(tmp_path))
    config = SimpleNamespace(validate=lambda:None,NODE_ID=trace.EXPECTED_NODE,HARDWARE='ED1-V2',VENDOR_FIRMWARE='2.1.6',APP_ROOT=str(tmp_path/'ed1'),NETWORK_MODE='LTE',UPLOAD_ENABLED=True)
    (tmp_path/'main.py').write_bytes((ROOT/'firmware/ed1_v2/main.py').read_bytes())
    with pytest.raises(ValueError, match='TRACE_FACTORY_BACKUP_NOT_VERIFIED'):
        trace.preflight(config)

@pytest.mark.parametrize('factory_present', [False, True])
def test_trace_delegates_existing_runtime_and_closes_client_without_replacing_files(tmp_path, monkeypatch, capsys, factory_present):
    monkeypatch.setattr(trace, 'DEVICE_ROOT', str(tmp_path))
    config = SimpleNamespace(validate=lambda:None,NODE_ID=trace.EXPECTED_NODE,HARDWARE='ED1-V2',VENDOR_FIRMWARE='2.1.6',APP_ROOT=str(tmp_path/'ed1'),NETWORK_MODE='LTE',UPLOAD_ENABLED=True,MQTT_PASSWORD='private-password')
    directory = tmp_path/'ed1/vendor-factory-backup-20261004'
    directory.mkdir(parents=True)
    factory = b'inspected factory'
    monkeypatch.setattr(trace, 'EXPECTED_FACTORY', hashlib.sha256(factory).hexdigest())
    (directory/'factory.py.original').write_bytes(factory)
    if factory_present:
        (tmp_path/'factory.py').write_bytes(factory)
    (tmp_path/'main.py').write_bytes((ROOT/'firmware/ed1_v2/main.py').read_bytes())
    (tmp_path/'boot.py').write_bytes(b'known boot')
    (tmp_path/'device_config.py').write_bytes(b'private identity')
    before = {p:p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    class Clock:
        ticks = 0
        @classmethod
        def ticks_ms(cls): return cls.ticks
        @staticmethod
        def ticks_diff(a,b): return a-b
        @classmethod
        def sleep_ms(cls,n): cls.ticks += n
        @staticmethod
        def gmtime(): return (2026,10,4,0,0,0,0,0)
    monkeypatch.setattr(trace, 'time', Clock)
    monkeypatch.setattr(trace, 'DURATION_MS', 1000)
    monkeypatch.setattr(trace.os, 'uname', lambda:SimpleNamespace(machine='HaaS506-ED1 module V2.1.6 with ESP32S3'))
    monkeypatch.setattr(sys, 'path', list(sys.path))
    monkeypatch.delitem(sys.modules, 'application', raising=False)
    calls = []
    class LTE:
        def active(self,v): calls.append(('active',v))
        def connect_unb(self): calls.append(('connect_unb',)); return True
        def isconnected(self): return True
        def status(self): return 6
    class Client:
        def connect(self,*args,**kwargs): calls.append(('connect',)); return 0
    ntp = SimpleNamespace(host='',timeout=0,settime=lambda:calls.append(('ntp',)))
    class Runtime:
        def __init__(self,cfg,mqtt_client_class):
            self.lte=LTE(); self.network_mode='LTE'; self.lte_phase='OFF'; self.client_type=mqtt_client_class
        @property
        def network_connected(self): return self.lte_phase=='READY'
        def _ntptime(self): return ntp
        def prepare(self):
            if self.lte_phase=='OFF':
                self.lte_phase='STARTING'
                return False
            if self.lte_phase=='STARTING':
                self.lte_phase='CONNECTING'
                return False
            if self.lte_phase=='CONNECTING':
                self.lte.active(True); self.lte.connect_unb()
                assert self.lte.isconnected() and self.lte.status()==6
                self.lte_phase='READY'; self.ntptime_module.settime()
            return True
    class App:
        last_error=None
        current={'seq':1}
        client=None
        def __init__(self,runtime): self.runtime=runtime
        def step(self):
            if not self.runtime.prepare():
                self.last_error='NETWORK_NOT_READY'
                return ['NETWORK_RETRY']
            self.last_error=None
            if self.client is None:
                self.client=self.runtime.client_type(); self.client.connect()
            return ['CONNECTED']
        def _disconnect(self): calls.append(('disconnect',)); self.client=None
    def run(**kwargs):
        app=App(kwargs['runtime']); app.step()
        return {'application':app}
    def verify_slot(*args):
        calls.append(('verify_slot',) + args)
    launcher=SimpleNamespace(select_slot=lambda *args:{'slot':'A','path':str(tmp_path/'ed1/apps/A'),'state':{'status':'HEALTHY','active_version':'1.1.0','pending_slot':None,'active_package_sha256':'inspected-app-hash'}},_manager=lambda *args:SimpleNamespace(verify_slot=verify_slot),run=run)
    for name,value in [('device_config',config),('main',launcher),('network_runtime',SimpleNamespace(Runtime=Runtime)),('wifi_runtime',SimpleNamespace(Client=Client))]:
        monkeypatch.setitem(sys.modules,name,value)
    trace.run_trace()
    output=capsys.readouterr().out
    assert 'MQTT_CONNECT_OK' in output and 'TRACE_FINAL_CONFIG_REVISION 1' in output
    assert "APP_MARKERS ('NETWORK_RETRY',) ERROR NETWORK_NOT_READY" in output
    assert 'TRACE_ERROR' not in output
    assert 'TRACE_DONE_STARTUP_FILES_UNCHANGED True' in output
    assert 'private-password' not in output
    assert calls==[('verify_slot','A','1.1.0','inspected-app-hash'),('active',True),('connect_unb',),('ntp',),('connect',),('disconnect',)]
    assert before=={p:p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}

def test_trace_never_imports_factory_or_removes_any_startup_file():
    import ast
    tree = ast.parse((ROOT/'scripts/ed1_v2_runtime_trace.py').read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(alias.name != 'factory' for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            assert node.module != 'factory'
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            assert node.func.attr not in ('remove', 'unlink', 'rename', 'mkdir')
            assert node.func.attr not in ('isalnum', 'isalpha', 'isdigit', 'isascii')
            if isinstance(node.func.value, ast.Name) and node.func.value.id == 'os':
                assert node.func.attr != 'replace'
