import copy
from pathlib import Path
import sys
import pytest
import json
import os
import subprocess

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mqtt_step1_install import verify_broker_mount_layout, InstallError
import mqtt_step1_install as installer
from unittest.mock import patch

NAME = '5e1836cc08318f48e3a451525b7fdac7f53c0ce8d2810631493860c3ae007bc6'


def mounts():
    return [
        {'Destination': '/mosquitto/config/mosquitto.conf', 'Source': '/etc/huahai-mqtt/mosquitto-step1.conf', 'RW': False, 'Type': 'bind'},
        {'Destination': '/mosquitto/certs', 'Source': '/data/huahai-mqtt/certificates', 'RW': False, 'Type': 'bind'},
        {'Destination': '/mosquitto/data', 'Source': '/data/huahai-mqtt/broker-data', 'RW': True, 'Type': 'bind'},
        {'Destination': '/mosquitto/log', 'Source': '/var/lib/docker/volumes/' + NAME + '/_data',
         'Name': NAME, 'RW': True, 'Type': 'volume', 'Driver': 'local'}]


def test_exact_observed_layout():
    assert verify_broker_mount_layout(mounts(), NAME) == NAME


@pytest.mark.parametrize('field,value', [('Type', 'bind'), ('Driver', 'nfs'), ('Source', '/etc'),
    ('RW', False), ('Name', 'unreviewed'), ('Destination', '/etc')])
def test_log_substitution_rejected(field, value):
    data = mounts()
    data[-1][field] = value
    with pytest.raises(InstallError):
        verify_broker_mount_layout(data, NAME)


@pytest.mark.parametrize('kind', ['extra', 'missing', 'duplicate', 'writable_cert', 'other_volume'])
def test_layout_drift_rejected(kind):
    data = mounts()
    expected = NAME
    if kind == 'extra':
        data.append(copy.copy(data[0]))
    elif kind == 'missing':
        data.pop()
    elif kind == 'duplicate':
        data[1] = copy.copy(data[0])
    elif kind == 'writable_cert':
        data[1]['RW'] = True
    else:
        expected = 'a' * 64
    with pytest.raises(InstallError):
        verify_broker_mount_layout(data, expected)


@pytest.mark.parametrize('field,value', [('Options', {'type': 'nfs'}), ('Scope', 'global'),
    ('Driver', 'external'), ('Mountpoint', '/etc'), ('Name', 'a' * 64)])
def test_volume_driver_substitution_rejected(field, value):
    host = object.__new__(installer.LinuxHost)
    host.runtime_image_id = lambda: 'pinned'
    host.ownership = lambda: {}
    info = {'Image': 'pinned', 'Config': {'User': '1883:1883', 'Labels': {'com.huahai.service': 'mqtt-broker'}},
            'HostConfig': {'PortBindings': {'8883/tcp': [{'HostIp': '127.0.0.1', 'HostPort': '18883'}]},
                'Memory': 128 * 1024**2, 'NanoCpus': 500000000, 'PidsLimit': 64,
                'SecurityOpt': ['no-new-privileges:true'], 'Privileged': False},
            'State': {'Running': False}, 'Mounts': mounts()}
    volume = {'Name': NAME, 'Driver': 'local', 'Scope': 'local', 'Options': None,
              'Mountpoint': '/var/lib/docker/volumes/' + NAME + '/_data'}
    volume[field] = value
    with patch.object(installer, 'run', side_effect=[json.dumps([info]).encode(), json.dumps([volume]).encode()]):
        with pytest.raises(InstallError, match='BROKER_LOG_VOLUME_DRIVER_MISMATCH'):
            host.verify_broker(running=False)


@pytest.mark.skipif(os.environ.get('HUAI_RUN_DOCKER_INTEGRATION') != '1', reason='opt-in local Docker check')
def test_real_official_image_implicit_log_mount(tmp_path):
    """Create only; never start or expose ports. Remove only our new container/volumes."""
    image = 'sha256:93a0bdfcbd9b7a86b36127cb81f54e1afd2019f12f39033458df405a027c03e3'
    config = tmp_path / 'mosquitto.conf'
    config.write_text('listener 8883\n')
    certs, data = tmp_path / 'certs', tmp_path / 'data'
    certs.mkdir()
    data.mkdir()
    command = ['docker', 'create', '--network', 'none', '--user', '1883:1883',
        '--mount', f'type=bind,src={config},dst=/mosquitto/config/mosquitto.conf,readonly',
        '--mount', f'type=bind,src={certs},dst=/mosquitto/certs,readonly',
        '--mount', f'type=bind,src={data},dst=/mosquitto/data', image]
    container = subprocess.check_output(command, text=True).strip()
    try:
        info = json.loads(subprocess.check_output(['docker', 'inspect', container]))[0]
        assert info['State']['Status'] == 'created' and not info['State']['Running']
        observed = info['Mounts']
        aliases = {str(config): '/etc/huahai-mqtt/mosquitto-step1.conf',
                   str(certs): '/data/huahai-mqtt/certificates',
                   str(data): '/data/huahai-mqtt/broker-data'}
        # Test uses disposable local bind sources, not production host directories.
        for item in observed:
            if item['Type'] == 'bind':
                item['Source'] = aliases[item['Source']]
        volume = verify_broker_mount_layout(observed)
        record = json.loads(subprocess.check_output(['docker', 'volume', 'inspect', volume]))[0]
        assert record['Driver'] == 'local' and record['Scope'] == 'local'
        assert record['Options'] in (None, {})
    finally:
        subprocess.run(['docker', 'rm', '--volumes', container], check=True, capture_output=True)
