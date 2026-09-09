import importlib.util
import json
import os
import stat
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('dispatcher', Path(__file__).parents[1] / 'scripts/huahai_deploy_dispatcher.py')
d = importlib.util.module_from_spec(spec)
spec.loader.exec_module(d)


def action(read_only=False):
    return dict(argv=[d.PYTHON, '-I', '-B', '/etc/huahai-deploy/check.py'], files={'/etc/huahai-deploy/check.py': 'a'*64}, read_only=read_only, timeout=10, codes=['VERIFIED'], hash_fields=['proof'], boolean_fields=[])


@pytest.mark.parametrize('raw', [b'{}', b'{"action_id":"x","path":"/root"}', b'{"action_id":"x","sha":"a"}', b'{"action_id":"x","args":[]}', b'{"action_id":"x","action_id":"y"}', b'{"action_id":NaN}', b'{"action_id":"../x"}', b'x'*4097, b'[]'])
def test_bad_request(raw):
    with pytest.raises(d.Rejected): d.request(raw)


def test_registry():
    assert d.registry(json.dumps({'version':1,'actions':{'check':action()}}))['check'] == action()


@pytest.mark.parametrize('field,value', [('argv',['/bin/sh','-c','id']), ('files',{}), ('timeout',True), ('read_only',1), ('codes',['password value']), ('hash_fields',['status'])])
def test_bad_registry(field,value):
    a=action(); a[field]=value
    with pytest.raises(d.Rejected): d.registry(json.dumps({'version':1,'actions':{'check':a}}))


def test_unknown(tmp_path):
    with pytest.raises(d.Rejected): d.dispatch(b'{"action_id":"bad"}',{},d.Journal(tmp_path))


def test_replay(tmp_path):
    calls=[]
    run=lambda a: calls.append(1) or {'status':'VERIFIED','proof':'b'*64}
    for first in [True,False]:
        if first: d.dispatch(b'{"action_id":"check"}',{'check':action()},d.Journal(tmp_path),run,lambda a:None)
        else:
            with pytest.raises(d.Rejected): d.dispatch(b'{"action_id":"check"}',{'check':action()},d.Journal(tmp_path),run,lambda a:None)
    assert len(calls)==1


def test_read_only_repeats(tmp_path):
    for _ in range(2): d.dispatch(b'{"action_id":"check"}',{'check':action(True)},d.Journal(tmp_path),lambda a:{'status':'VERIFIED'},lambda a:None)
    assert not list(tmp_path.iterdir())


def test_journal_failure_no_launch(tmp_path):
    class Broken:
        def begin(self,*args): raise OSError('disk')
    calls=[]
    with pytest.raises(OSError): d.dispatch(b'{"action_id":"check"}',{'check':action()},Broken(),lambda a:calls.append(1),lambda a:None)
    assert calls==[]


def test_unapproved_content_no_launch(tmp_path,monkeypatch):
    monkeypatch.setattr(d,'trusted',lambda *a,**k:None)
    monkeypatch.setattr(d,'read_trusted',lambda *a,**k:b'wrong')
    with pytest.raises(d.Rejected,match='ARTIFACT'): d.dispatch(b'{"action_id":"check"}',{'check':action()},d.Journal(tmp_path))
    assert not list(tmp_path.iterdir())


def test_failed_never_replays(tmp_path):
    def fail(_): raise d.Rejected('ACTION_TIMEOUT')
    with pytest.raises(d.Rejected): d.dispatch(b'{"action_id":"check"}',{'check':action()},d.Journal(tmp_path),fail,lambda a:None)
    assert json.loads((tmp_path/'check.finished.json').read_text())['status']=='REQUIRES_ATTENTION'
    with pytest.raises(d.Rejected,match='ALREADY'): d.dispatch(b'{"action_id":"check"}',{'check':action()},d.Journal(tmp_path),fail,lambda a:None)


@pytest.mark.parametrize('raw',[b'{"status":"SECRET"}', b'{"status":"VERIFIED","proof":"password"}', b'{"status":"VERIFIED","proof":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","secret":"oops"}'])
def test_no_child_leak(raw):
    with pytest.raises(d.Rejected): d.sanitized_result(raw,action())


def test_sanitized_result():
    value={'status':'VERIFIED','proof':'a'*64}
    assert d.sanitized_result(json.dumps(value),action())==value


@pytest.mark.parametrize('fields',[['status'], ['proof'], ['services_started','services_started'], ['bad field']])
def test_bad_boolean_schema(fields):
    a=action(); a['boolean_fields']=fields
    with pytest.raises(d.Rejected): d.registry(json.dumps({'version':1,'actions':{'check':a}}))


@pytest.mark.parametrize('flag',[0,1,'false',None,{},[]])
def test_non_boolean_rejected(flag):
    a=action(); a['boolean_fields']=['services_started']
    with pytest.raises(d.Rejected): d.sanitized_result(json.dumps({'status':'VERIFIED','proof':'a'*64,'services_started':flag}),a)


@pytest.mark.parametrize('code,hashes,flags',[
    ('POSTROLLBACK_EVIDENCE_COLLECTED',['state_sha256'],['services_started']),
    ('POSTROLLBACK_INSPECT_VERIFIED',[],['services_started']),
    ('MQTT_POSTROLLBACK_RUNTIME_VERIFIED',[],['real_device_verified']),
])
def test_recovery_output_shapes(code,hashes,flags):
    a=action(); a.update(codes=[code],hash_fields=hashes,boolean_fields=flags)
    d.registry(json.dumps({'version':1,'actions':{'check':a}}))
    value={'status':code,**{k:'a'*64 for k in hashes},**{k:False for k in flags}}
    assert d.sanitized_result(json.dumps(value),a)==value


def fake_stat(mode, uid=0):
    return os.stat_result((mode,1,1,1,uid,0,10,0,0,0))


def test_interpreter_link_chain_trusted(monkeypatch):
    records={Path('/'):fake_stat(stat.S_IFDIR|0o755),Path('/opt'):fake_stat(stat.S_IFDIR|0o755),Path('/opt/python'):fake_stat(stat.S_IFLNK|0o777),Path('/opt/runtime'):fake_stat(stat.S_IFREG|0o755)}
    monkeypatch.setattr(Path,'lstat',lambda self:records[self])
    monkeypatch.setattr(Path,'stat',lambda self:records[Path('/opt/runtime') if self==Path('/opt/python') else self])
    monkeypatch.setattr(os,'readlink',lambda p:'runtime')
    assert stat.S_ISREG(d.trusted('/opt/python',allow_links=True).st_mode)
    with pytest.raises(d.Rejected,match='SYMLINK'): d.trusted('/opt/python')
    records[Path('/opt/runtime')]=fake_stat(stat.S_IFREG|0o755,uid=1000)
    with pytest.raises(d.Rejected,match='OWNER'): d.trusted('/opt/python',allow_links=True)


def test_private_registry_modes(monkeypatch):
    records={Path('/'):fake_stat(stat.S_IFDIR|0o755),Path('/registry'):fake_stat(stat.S_IFREG|0o600)}
    monkeypatch.setattr(Path,'lstat',lambda self:records[self])
    monkeypatch.setattr(Path,'stat',lambda self:records[self])
    d.trusted('/registry',private=True)
    records[Path('/registry')]=fake_stat(stat.S_IFREG|0o644)
    with pytest.raises(d.Rejected,match='PRIVATE'): d.trusted('/registry',private=True)
    records[Path('/registry')]=fake_stat(stat.S_IFLNK|0o777)
    with pytest.raises(d.Rejected,match='SYMLINK'): d.trusted('/registry',private=True)


def test_entry_uses_isolated_distro_python_without_site():
    entry=(Path(__file__).parents[1]/'scripts/huahai_deploy_ssh_entry.sh').read_text()
    assert 'exec /usr/bin/sudo -n -- /usr/bin/python3 -I -S -B /etc/huahai-deploy/huahai_deploy_dispatcher.py' in entry
    assert '/opt/huahai-iot-platform/.venv' not in entry
    assert '"${SSH_ORIGINAL_COMMAND-}" != \'huahai-deploy-v1\'' in entry
