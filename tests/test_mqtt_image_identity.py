import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from mqtt_image_identity import CONFIG_ID, MANIFEST_ID, LAYER_IDS, validate_identity
from mqtt_image_identity import validate_archive
from unittest.mock import Mock, patch
from types import SimpleNamespace
import json
import mqtt_step1_install as installer


def record(identity):
    image = {'Id': identity, 'Architecture': 'amd64', 'Os': 'linux',
             'RootFS': {'Type': 'layers', 'Layers': list(LAYER_IDS)}}
    if identity == MANIFEST_ID:
        image['Descriptor'] = {'digest': MANIFEST_ID,
                              'mediaType': 'application/vnd.oci.image.manifest.v1+json'}
    return [image]


@pytest.mark.parametrize('identity', [CONFIG_ID, MANIFEST_ID])
def test_accept_exact_content(identity):
    assert validate_identity(record(identity), identity) == identity


@pytest.mark.parametrize('field,value', [('Id', CONFIG_ID), ('Architecture', 'arm64'),
                                       ('Os', 'windows'), ('RootFS', None), ('Descriptor', None)])
def test_reject_changed_manifest_identity(field, value):
    data = record(MANIFEST_ID)
    data[0][field] = value
    with pytest.raises(ValueError):
        validate_identity(data, MANIFEST_ID)


@pytest.mark.parametrize('layers', [[], list(reversed(LAYER_IDS)), LAYER_IDS + [CONFIG_ID]])
def test_reject_layer_drift(layers):
    data = record(CONFIG_ID)
    data[0]['RootFS']['Layers'] = copy.copy(layers)
    with pytest.raises(ValueError):
        validate_identity(data, CONFIG_ID)


@pytest.mark.parametrize('data', [None, {}, [], [None], [{}, {}]])
def test_reject_invalid_inspection(data):
    with pytest.raises(ValueError):
        validate_identity(data, CONFIG_ID)


def test_reject_mutable_reference():
    with pytest.raises(ValueError):
        validate_identity(record(CONFIG_ID), 'eclipse-mosquitto:latest')


@pytest.mark.parametrize('descriptor', [{}, {'digest': CONFIG_ID,
    'mediaType': 'application/vnd.oci.image.manifest.v1+json'},
    {'digest': MANIFEST_ID, 'mediaType': 'application/vnd.oci.image.index.v1+json'}])
def test_reject_wrong_descriptor(descriptor):
    data = record(MANIFEST_ID)
    data[0]['Descriptor'] = descriptor
    with pytest.raises(ValueError):
        validate_identity(data, MANIFEST_ID)


@pytest.mark.parametrize('identity,requested', [(CONFIG_ID, MANIFEST_ID),
                                               (MANIFEST_ID, CONFIG_ID)])
def test_reject_cross_identity_response(identity, requested):
    with pytest.raises(ValueError):
        validate_identity(record(identity), requested)


@pytest.mark.parametrize('root', [{'Type': 'other', 'Layers': LAYER_IDS},
    {'Type': 'layers', 'Layers': [CONFIG_ID, *LAYER_IDS[1:]]}])
def test_reject_rootfs_substitution(root):
    data = record(CONFIG_ID)
    data[0]['RootFS'] = root
    with pytest.raises(ValueError):
        validate_identity(data, CONFIG_ID)


@pytest.mark.parametrize('identity', [CONFIG_ID, MANIFEST_ID])
def test_loader_persists_verified_runtime_identity(identity):
    host = object.__new__(installer.LinuxHost)
    host.args = SimpleNamespace(image='fixed.tar', recovery_manifest=None)
    host.validate_artifacts = Mock()
    owned = {}
    host.ownership = lambda: owned
    host.save_ownership = Mock()

    def run(argv, **kwargs):
        if argv[:2] == ['docker', 'load']:
            return b'loaded'
        return json.dumps(record(identity) if argv[-1] == identity else []).encode()

    with patch('mqtt_step1_install.run', side_effect=run), patch('mqtt_image_identity.validate_archive'):
        host.load_and_verify_image()
    assert owned['runtime_image_id'] == identity
    host.save_ownership.assert_called_once()


def test_actual_frozen_archive():
    archive = Path(__file__).resolve().parents[1] / 'release/mqtt-dependencies/mosquitto-amd64.tar'
    if not archive.exists():
        pytest.skip('offline release artifact not present')
    assert validate_archive(archive) == (CONFIG_ID, MANIFEST_ID)


def test_reject_different_archive(tmp_path):
    archive = tmp_path / 'wrong.tar'
    archive.write_bytes(b'not the independently approved archive')
    with pytest.raises(ValueError, match='ARCHIVE_DIGEST_MISMATCH'):
        validate_archive(archive)


def test_recorded_stop_identity_does_not_require_archive_or_image_lookup():
    host = object.__new__(installer.LinuxHost)
    host.ownership = lambda: {'runtime_image_id': MANIFEST_ID}
    with patch('mqtt_image_identity.validate_archive', side_effect=AssertionError), \
            patch('mqtt_step1_install.run', side_effect=AssertionError):
        assert host.recorded_image_id() == MANIFEST_ID


def test_changed_compose_blocks_creation():
    host = object.__new__(installer.LinuxHost)
    host.broker_file_bytes = lambda name: b'approved'
    with patch('mqtt_step1_install.run', return_value=b'') as runner, \
            patch('mqtt_step1_install.root_trusted_path'), \
            patch('mqtt_step1_install.regular_bytes', return_value=b'changed'):
        with pytest.raises(installer.InstallError, match='BROKER_FILE_DRIFT_BEFORE_CREATE'):
            host.start_and_verify_loopback_broker()
    assert all('create' not in call.args[0] for call in runner.call_args_list)
