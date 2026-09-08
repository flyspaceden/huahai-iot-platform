import copy
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
import zipfile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mqtt_step1_gate as gate


class OfflineGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def tar(self, entries, filename='test.tar'):
        path = self.root / filename
        with tarfile.open(path, 'w') as archive:
            for name, data, kind in entries:
                info = tarfile.TarInfo(name)
                info.type = kind
                if kind == tarfile.REGTYPE:
                    info.size = len(data)
                    archive.addfile(info, io.BytesIO(data))
                else:
                    info.linkname = 'target'
                    archive.addfile(info)
        return path

    def image(self, arch='amd64', os_name='linux', extra=(), config_id=None):
        config = json.dumps({'architecture': arch, 'os': os_name}).encode()
        image_id = 'sha256:' + gate.digest(config)
        entries = [('manifest.json', json.dumps([{'Config': 'config.json', 'RepoTags': None,
                                                'Layers': ['layer.tar']}]).encode(), tarfile.REGTYPE),
                   ('config.json', config, tarfile.REGTYPE),
                   ('layer.tar', b'layer fixture', tarfile.REGTYPE)] + list(extra)
        path = self.tar(entries)
        return path, gate.file_sha(path), config_id or image_id

    def plan(self, extra=()):
        data = b'print("frozen")\n'
        path = self.tar([('modules/test.py', data, tarfile.REGTYPE)] + list(extra))
        frozen = {'sha256': gate.file_sha(path), 'members': {'modules/test.py': gate.digest(data)}}
        plan = {'scope': 'step1_loopback_test_only', 'image_id': gate.IMAGE_ID,
                'binding': {'host': '127.0.0.1', 'host_port': 18883, 'container_port': 8883},
                'payload': {'path': str(path), **copy.deepcopy(frozen)},
                'public_ports': [], 'website_tls_source': None, 'production_key_path': None,
                'sender_timers': False, 'device_enable': False}
        return plan, frozen

    def test_image_without_repotags(self):
        path, sha, image_id = self.image()
        self.assertEqual(gate.validate_image(path, sha, image_id)['platform'], 'linux/amd64')

    def test_image_hash_and_config_hash(self):
        path, sha, image_id = self.image()
        with self.assertRaisesRegex(gate.GateError, 'archive SHA256'):
            gate.validate_image(path, '0' * 64, image_id)
        with self.assertRaisesRegex(gate.GateError, 'config ID'):
            gate.validate_image(path, sha, 'sha256:' + '0' * 64)

    def test_wrong_image_platform(self):
        for arch, os_name in [('arm64', 'linux'), ('amd64', 'windows')]:
            with self.subTest(arch=arch, os=os_name):
                with self.assertRaisesRegex(gate.GateError, 'linux/amd64'):
                    gate.validate_image(*self.image(arch, os_name))

    def test_duplicate_manifest_and_config(self):
        for name in ('manifest.json', 'config.json'):
            with self.subTest(name=name), self.assertRaisesRegex(gate.GateError, 'duplicate'):
                gate.validate_image(*self.image(extra=[(name, b'{}', tarfile.REGTYPE)]))

    def test_unsafe_archive_members(self):
        for name, kind in [('a/../bad', tarfile.REGTYPE), ('/bad', tarfile.REGTYPE),
                           ('a/._bad', tarfile.REGTYPE), ('__MACOSX/bad', tarfile.REGTYPE),
                           ('symlink', tarfile.SYMTYPE), ('hardlink', tarfile.LNKTYPE),
                           ('a\\bad', tarfile.REGTYPE), ('C:/bad', tarfile.REGTYPE)]:
            with self.subTest(name=name), self.assertRaises(gate.GateError):
                gate.validate_image(*self.image(extra=[(name, b'bad', kind)]))

    def test_wheel_metadata_and_hash(self):
        path = self.root / 'fixture.whl'
        for name, version, valid in [('paho-mqtt', '2.1.0', True), ('paho_mqtt', '2.1.0', True),
                                     ('different', '2.1.0', False), ('paho-mqtt', '1.0.0', False)]:
            with self.subTest(name=name, version=version):
                with zipfile.ZipFile(path, 'w') as archive:
                    archive.writestr('paho_mqtt-2.1.0.dist-info/METADATA',
                                     f'Name: {name}\nVersion: {version}\n')
                if valid:
                    gate.validate_wheel(path, gate.file_sha(path))
                else:
                    with self.assertRaises(gate.GateError):
                        gate.validate_wheel(path, gate.file_sha(path))
        with self.assertRaisesRegex(gate.GateError, 'wheel SHA256'):
            gate.validate_wheel(path, '0' * 64)

    def test_good_plan_is_not_installation_approval(self):
        plan, frozen = self.plan()
        self.assertIs(gate.validate_plan(plan, frozen)['installation_ready'], False)

    def test_plan_scope_and_capability_negatives(self):
        changes = {'scope': 'production', 'image_id': 'mosquitto:latest', 'public_ports': [8883],
                   'website_tls_source': '/website/key', 'production_key_path': '/prod/key',
                   'sender_timers': True, 'device_enable': True, 'extra_command': 'install'}
        for key, value in changes.items():
            with self.subTest(key=key), self.assertRaises(gate.GateError):
                plan, frozen = self.plan()
                plan[key] = value
                gate.validate_plan(plan, frozen)

    def test_plan_bindings(self):
        for key, value in [('host', '0.0.0.0'), ('host', '::'), ('host_port', 8883),
                           ('container_port', 1883), ('host_port', '18883'), ('host_port', 18883.0)]:
            with self.subTest(key=key, value=value), self.assertRaises(gate.GateError):
                plan, frozen = self.plan()
                plan['binding'][key] = value
                gate.validate_plan(plan, frozen)

    def test_payload_freeze_is_independent(self):
        plan, frozen = self.plan()
        plan['payload']['members']['modules/test.py'] = '0' * 64
        with self.assertRaisesRegex(gate.GateError, 'independent freeze'):
            gate.validate_plan(plan, frozen)

    def test_payload_no_extra_members_even_with_matching_archive_hash(self):
        for name, kind in [('extra.py', tarfile.REGTYPE), ('modules/', tarfile.DIRTYPE),
                           ('modules/._test.py', tarfile.REGTYPE), ('link', tarfile.SYMTYPE),
                           ('hardlink', tarfile.LNKTYPE), ('../bad', tarfile.REGTYPE)]:
            with self.subTest(name=name), self.assertRaises(gate.GateError):
                gate.validate_plan(*self.plan(extra=[(name, b'bad', kind)]))

    def test_payload_member_digest_checked(self):
        plan, frozen = self.plan()
        frozen['members']['modules/test.py'] = '0' * 64
        plan['payload']['members'] = copy.deepcopy(frozen['members'])
        with self.assertRaisesRegex(gate.GateError, 'member SHA256'):
            gate.validate_plan(plan, frozen)

    def test_json_duplicates_and_size(self):
        with self.assertRaisesRegex(gate.GateError, 'duplicate JSON'):
            gate.parse_json(b'{"x":1,"x":2}')
        with self.assertRaisesRegex(gate.GateError, 'size limit'):
            gate.parse_json(b' ' * (gate.MAX_JSON + 1))

    def test_archive_limits(self):
        path, sha, image_id = self.image()
        from unittest.mock import patch
        with patch.object(gate, 'MAX_MEMBERS', 1), self.assertRaisesRegex(gate.GateError, 'limit'):
            gate.validate_image(path, sha, image_id)
        with patch.object(gate, 'MAX_EXPANDED', 1), self.assertRaisesRegex(gate.GateError, 'limit'):
            gate.validate_image(path, sha, image_id)
        with patch.object(gate, 'MAX_ARCHIVE', 1), self.assertRaisesRegex(gate.GateError, 'limit'):
            gate.file_sha(path)


if __name__ == '__main__':
    unittest.main()
