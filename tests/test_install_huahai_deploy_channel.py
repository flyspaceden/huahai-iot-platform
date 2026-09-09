"""Pure/no-effect candidate tests. No account, SSH or filesystem host mutation."""
import base64
import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location('channel', Path(__file__).parents[1] / 'scripts/install_huahai_deploy_channel.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

def key():
    blob = b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20' + bytes(range(32))
    return b'ssh-ed25519 ' + base64.b64encode(blob) + b' website\n'

def test_public_key():
    assert m.public_key(key()).startswith('ssh-ed25519 ')

@pytest.mark.parametrize('data', [b'PRIVATE KEY\n', key() + key(), key().replace(b'ssh-ed25519 ', b'ssh-rsa ', 1), b'ssh-ed25519 AAAA\n', key().rstrip()])
def test_invalid_keys(data):
    with pytest.raises((RuntimeError, ValueError)):
        m.public_key(data)

def test_scope_and_sudo():
    files, flags = m.configs(m.public_key(key()))
    sudo = files[m.SUDO][0].decode()
    assert sudo == 'huahai-deploy ALL=(root) NOPASSWD: NOSETENV: /usr/bin/python3 -I -S -B /etc/huahai-deploy/huahai_deploy_dispatcher.py\n'
    assert not any('cert-sync' in str(p) for p in m.TARGETS)
    assert Path('/etc/ssh/sshd_config') not in m.TARGETS
    assert flags['DisableForwarding'] == 'yes'
    assert flags['PermitUserRC'] == 'no'
    assert flags['MaxSessions'] == '1'
    assert files[m.DROP][0].endswith(b'Match all\n')
    assert b'from="172.17.228.114/32",restrict,command="/opt/huahai-deploy/ssh-entry.sh"' in files[m.AUTH][0]
    assert files[m.REGISTRY][0] == b'{"actions":{},"version":1}\n'

@pytest.mark.parametrize('value', ['../root', '20260909', '20260909T000000Z', '20260909T000000Z-abcdefgh', '20260909T000000Z-12345678\nx'])
def test_bad_batches(value):
    with pytest.raises(RuntimeError):
        m.batch(value)

def test_batch():
    assert m.batch('20260909T000000Z-12345678') == '20260909T000000Z-12345678'

def test_collision_no_effect(tmp_path):
    p = tmp_path / 'existing'
    p.write_text('keep')
    with pytest.raises(RuntimeError, match='TARGET_COLLISION'):
        m.write_new(p, b'overwrite', 0o600)
    assert p.read_text() == 'keep'

def test_home_is_distinct_public_traversable():
    assert m.HOME == Path('/var/lib/huahai-deploy-home')
    assert m.HOME != m.STATE
    source = Path(m.__file__).read_text()
    assert '(STATE, 0o700), (HOME, 0o755)' in source
    assert "'--home-dir', str(HOME)" in source

def test_exclusive_collision_does_not_record(tmp_path, monkeypatch):
    p = tmp_path / 'existing'
    p.write_bytes(b'same')
    # Simulate race after successful absent() precheck.
    monkeypatch.setattr(m, 'absent', lambda p: None)
    owned = []
    with pytest.raises(FileExistsError):
        m.write_new(p, b'same', 0o600, lambda *identity: owned.append(identity))
    assert owned == []
    assert p.read_bytes() == b'same'

def test_successful_open_records_inode(tmp_path, monkeypatch):
    p = tmp_path / 'new'
    monkeypatch.setattr(m, 'absent', lambda p: None)
    owned = []
    m.write_new(p, b'new', 0o600, lambda *identity: owned.append(identity))
    assert owned == [(p.stat().st_dev, p.stat().st_ino)]

def test_replaced_inode_rejected(tmp_path, monkeypatch):
    p = tmp_path / 'owned'
    p.write_bytes(b'same')
    original = p.stat()
    p.rename(tmp_path / 'old')
    p.write_bytes(b'same')
    monkeypatch.setattr(m, 'TARGETS', {p})
    monkeypatch.setattr(m, 'read', lambda p: p.read_bytes())
    with pytest.raises(RuntimeError, match='ROLLBACK_FILE_DRIFT'):
        m.verify_owned(p, m.sha(b'same'), original.st_dev, original.st_ino)
    assert p.read_bytes() == b'same'

def test_effective_rejects_missing(monkeypatch):
    monkeypatch.setattr(m, 'effective', lambda *a: b'forcecommand none\n')
    with pytest.raises(RuntimeError, match='SSH_EFFECTIVE_MISMATCH'):
        m.verify_flags()

def test_effective_exact(monkeypatch):
    flags = m.configs('')[1]
    monkeypatch.setattr(m, 'effective', lambda *a: ''.join(f'{k.lower()} {v}\n' for k, v in flags.items()).encode())
    m.verify_flags()

def test_rollback_revoke_key_first():
    # Static scope contract: prevents a refactor to reverse creation order.
    source = Path(m.__file__).read_text()
    assert 'priority = {AUTH: 0, SUDO: 1, DROP: 2}' in source
    assert "'-L', '-e', '1', '-s', '/usr/sbin/nologin'" in source
    assert 'userdel' not in source
    assert 'shell=True' not in source
