import io
import json
import os
from pathlib import Path
import stat
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import mqtt_encrypted_transfer as transfer

OLD_OPENSSL = '/Users/jamesheden/opt/anaconda3/bin/openssl'


class TransferTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.content = b'frozen payload\n'
        self.archive = self.make_archive([('modules/source.py', self.content, tarfile.REGTYPE)])
        self.freeze = self.root / 'freeze.json'
        self.write_manifest(self.freeze, {'sha256': transfer.sha256(self.archive),
                                         'members': {'modules/source.py': transfer.hashlib.sha256(self.content).hexdigest()}})

    def write_manifest(self, path, obj):
        transfer.private_write(path, json.dumps(obj).encode())

    def make_archive(self, entries, filename='payload.tar'):
        path = self.root / filename
        with tarfile.open(path, 'w') as archive:
            for name, data, kind in entries:
                member = tarfile.TarInfo(name)
                member.type = kind
                if kind == tarfile.REGTYPE:
                    member.size = len(data)
                    archive.addfile(member, io.BytesIO(data))
                else:
                    member.linkname = 'target'
                    archive.addfile(member)
        return path

    def pack(self):
        path = self.root / 'packed'
        transfer.pack(self.archive, self.freeze, path, local_test=True)
        return path

    def unpack(self, packed, **overrides):
        options = dict(cipher_path=packed / 'bundle.enc', manifest_path=packed / 'transfer-manifest.json',
                       key_path=packed / 'transfer.key', output=self.root / 'unpacked',
                       openssl=OLD_OPENSSL, local_test=True)
        options.update(overrides)
        return transfer.unpack(**options)

    def test_real_363_encrypt_111_decrypt_salt8_and_permissions(self):
        packed = self.pack()
        cipher = (packed / 'bundle.enc').read_bytes()
        self.assertEqual(cipher[:8], b'Salted__')
        self.assertEqual(len(cipher) % 16, 0)
        result = self.unpack(packed)
        self.assertFalse(result['installed'])
        self.assertEqual((Path(result['payload_path']) / 'modules/source.py').read_bytes(), self.content)
        for path in [packed, self.root / 'unpacked', Path(result['payload_path']), Path(result['payload_path']) / 'modules']:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o700)
        for path in [packed / 'transfer.key', packed / 'transfer-manifest.json', packed / 'bundle.enc',
                     Path(result['payload_path']) / 'modules/source.py']:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual({p.name for p in packed.iterdir()}, {'bundle.enc', 'transfer.key', 'transfer-manifest.json'})

    def test_cipher_tamper_rejected_before_openssl(self):
        packed = self.pack()
        cipher = packed / 'bundle.enc'
        content = bytearray(cipher.read_bytes())
        content[-1] ^= 1
        cipher.write_bytes(content)
        with patch.object(transfer, 'crypt') as crypt:
            with self.assertRaisesRegex(transfer.TransferError, 'ciphertext SHA256'):
                self.unpack(packed)
            crypt.assert_not_called()
        self.assertFalse((self.root / 'unpacked').exists())

    def test_wrong_key_fails_closed(self):
        packed = self.pack()
        key = self.root / 'wrong.key'
        transfer.private_write(key, b'0' * 64 + b'\n')
        with self.assertRaises(transfer.TransferError):
            self.unpack(packed, key_path=key)
        self.assertFalse((self.root / 'unpacked').exists())

    def test_plain_digest_mismatch(self):
        packed = self.pack()
        manifest = transfer.read_manifest(packed / 'transfer-manifest.json', local_test=True)
        manifest['plain_sha256'] = '0' * 64
        changed = self.root / 'changed.json'
        self.write_manifest(changed, manifest)
        with self.assertRaisesRegex(transfer.TransferError, 'plaintext SHA256'):
            self.unpack(packed, manifest_path=changed)

    def test_archive_rejections(self):
        for index, (name, kind) in enumerate([('../escape', tarfile.REGTYPE), ('/absolute', tarfile.REGTYPE),
                                             ('symlink', tarfile.SYMTYPE), ('hardlink', tarfile.LNKTYPE),
                                             ('__MACOSX/x', tarfile.REGTYPE), ('a/._x', tarfile.REGTYPE),
                                             ('dir/', tarfile.DIRTYPE), ('extra', tarfile.REGTYPE)]):
            path = self.make_archive([('modules/source.py', self.content, tarfile.REGTYPE),
                                      (name, b'x', kind)], str(index) + '.tar')
            with self.subTest(name=name), self.assertRaises(transfer.TransferError):
                transfer.verify_archive(path, transfer.sha256(path), transfer.read_manifest(self.freeze, local_test=True)['members'])
        duplicate = self.make_archive([('a', b'a', tarfile.REGTYPE), ('a', b'a', tarfile.REGTYPE)], 'duplicate.tar')
        with self.assertRaisesRegex(transfer.TransferError, 'duplicate'):
            transfer.verify_archive(duplicate, transfer.sha256(duplicate), {'a': transfer.hashlib.sha256(b'a').hexdigest()})

    def test_missing_member_and_wrong_member_hash(self):
        expected = transfer.read_manifest(self.freeze, local_test=True)['members']
        for members in [dict(expected, missing='0' * 64), {'modules/source.py': '0' * 64}]:
            with self.assertRaises(transfer.TransferError):
                transfer.verify_archive(self.archive, transfer.sha256(self.archive), members)

    def test_private_key_manifest_and_user_required(self):
        packed = self.pack()
        os.chmod(packed / 'transfer.key', 0o644)
        with self.assertRaisesRegex(transfer.TransferError, 'private file'):
            self.unpack(packed)
        os.chmod(packed / 'transfer.key', 0o600)
        os.chmod(packed / 'transfer-manifest.json', 0o644)
        with self.assertRaisesRegex(transfer.TransferError, 'private file'):
            self.unpack(packed)
        with patch.object(transfer.os, 'geteuid', return_value=1000), self.assertRaisesRegex(transfer.TransferError, 'root required'):
            transfer.check_user(False)

    def test_size_limits(self):
        with patch.object(transfer, 'MAX_EXPANDED', 1), self.assertRaisesRegex(transfer.TransferError, 'limit'):
            transfer.verify_archive(self.archive, transfer.sha256(self.archive), transfer.read_manifest(self.freeze, local_test=True)['members'])
        with self.assertRaisesRegex(transfer.TransferError, 'limit'):
            transfer.check_file(self.archive, limit=1)

    def test_existing_output_never_overwritten(self):
        packed = self.pack()
        with self.assertRaises(FileExistsError):
            transfer.pack(self.archive, self.freeze, packed, local_test=True)
        self.assertTrue((packed / 'transfer.key').is_file())

    def test_bad_archive_pack_removes_private_output(self):
        frozen = transfer.read_manifest(self.freeze, local_test=True)
        frozen['members']['modules/source.py'] = '0' * 64
        bad = self.root / 'bad.json'
        self.write_manifest(bad, frozen)
        with self.assertRaises(transfer.TransferError):
            transfer.pack(self.archive, bad, self.root / 'failed', local_test=True)
        self.assertFalse((self.root / 'failed').exists())

    def test_production_parent_chain_rejects_symlink_writable_or_foreign_owner(self):
        from types import SimpleNamespace
        safe = SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=0)
        for unsafe in [SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_uid=0),
                       SimpleNamespace(st_mode=stat.S_IFDIR | 0o777, st_uid=0),
                       SimpleNamespace(st_mode=stat.S_IFDIR | 0o755, st_uid=99999)]:
            def fake_stat(path):
                return unsafe if str(path) == '/trusted/unsafe' else safe
            with patch.object(Path, 'lstat', fake_stat), self.assertRaisesRegex(transfer.TransferError, 'ancestor'):
                transfer.check_parent_chain('/trusted/unsafe/output')
        with patch.object(Path, 'lstat', return_value=safe):
            transfer.check_parent_chain('/trusted/private/output')

    def test_cleanup_refuses_replaced_directory_identity(self):
        created = transfer.new_output(self.root / 'created', local_test=True)
        with self.assertRaisesRegex(transfer.TransferError, 'refusing cleanup'):
            transfer.cleanup_created(created, (-1, -1), local_test=True)
        self.assertTrue(created.is_dir())


if __name__ == '__main__':
    unittest.main()
