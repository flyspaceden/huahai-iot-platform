"""No real accounts/configs/network: temporary files and mocked subprocess only."""
import base64
import importlib.util
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("stage_a", Path(__file__).resolve().parents[1] / "scripts/cert_sync_stage_a.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class StageATests(unittest.TestCase):
    def test_account_marker_is_safe_gecos_and_batch_bound(self):
        marker = m.account_marker("20260908T004631Z")
        self.assertEqual(marker, "huahai-cert-stage-a-20260908T004631Z")
        self.assertFalse(any(c in marker for c in ":\n\r"))
        self.assertLess(len(marker), 100)
        for invalid in ["20260908:004631Z", "20260908T004631Z\n", None, "../batch"]:
            with self.assertRaisesRegex(RuntimeError, "marker batch"):
                m.account_marker(invalid)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.trust = patch.object(m, "trusted")
        self.trust.start()
        self.addCleanup(self.trust.stop)

    def key(self):
        blob = b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + bytes(range(32))
        p = self.root / "public.pub"
        p.write_text("ssh-ed25519 " + base64.b64encode(blob).decode() + " trusted\n")
        return p

    def test_public_key_shape_and_fingerprint(self):
        p = self.key()
        key, fp = m.public_key(p)
        self.assertTrue(fp.startswith("SHA256:"))
        self.assertEqual(m.public_key(p, fp)[0], key)
        with self.assertRaisesRegex(RuntimeError, "fingerprint"):
            m.public_key(p, m.HOST_FP)

    def test_public_key_rejects_multiple_or_private_input(self):
        p = self.key()
        for bad in [p.read_text() * 2, "-----BEGIN OPENSSH PRIVATE KEY-----", "ssh-ed25519 AAAA"]:
            p.write_text(bad)
            with self.assertRaises(RuntimeError):
                m.public_key(p)

    def test_manifest_exact_hash_gate(self):
        manifest = {}
        for name in m.FILES:
            data = ("# " + name).encode()
            (self.root / name).write_bytes(data)
            manifest[name] = m.digest(data)
        path = self.root / "manifest.json"
        path.write_text(json.dumps(manifest))
        args = SimpleNamespace(manifest=str(path), payload_sha=m.digest(path.read_bytes()), payload_dir=str(self.root))
        with patch.object(m, "trusted"):
            self.assertEqual(set(m.payload(args)), m.FILES)
            (self.root / next(iter(m.FILES))).write_text("changed")
            with self.assertRaisesRegex(RuntimeError, "mismatch"):
                m.payload(args)
        manifest["unexpected.sh"] = "0" * 64
        path.write_text(json.dumps(manifest))
        args.payload_sha = m.digest(path.read_bytes())
        with self.assertRaisesRegex(RuntimeError, "EXACT"):
            m.payload(args)

    def test_manifest_file_itself_is_pinned(self):
        p = self.root / "manifest.json"
        p.write_text('{"settings":{"public_key":"frozen"}}')
        with self.assertRaisesRegex(RuntimeError, "manifest SHA"):
            m.payload(SimpleNamespace(manifest=str(p), payload_sha="0" * 64))

    def test_iot_restrictions_and_sudo_no_args(self):
        args = SimpleNamespace(role="iot", batch="20260907T010203Z", payload_sha="a", public_key=self.key())
        cfg = m.configs(args)
        ssh = cfg[m.DROPIN][0].decode()
        for flag in ["ForceCommand /opt/huahai-mqtt-certificate/mqtt_certificate_ssh_entry.sh",
                     "PasswordAuthentication no", "DisableForwarding yes", "PermitTTY no",
                     "PermitTunnel no", "PermitUserRC no", "MaxSessions 1", "Match all"]:
            self.assertIn(flag, ssh)
        self.assertIn('172.17.228.114/32",restrict,command=', cfg[m.AUTH][0].decode())
        sudo = cfg[m.SUDO][0].decode()
        self.assertTrue(sudo.endswith('mqtt_certificate_receive_wrapper.sh ""\n'))
        self.assertIn("NOSETENV", sudo)

    def test_website_alias_strict_independent_trust(self):
        with patch.object(m, "settings", return_value={"public_key": "ssh-ed25519 PUBLIC"}):
            cfg = m.configs(SimpleNamespace(role="website"))
        ssh = cfg[m.CONFIG][0].decode()
        for flag in ["Host huahai-mqtt-certificate-receiver", "StrictHostKeyChecking yes",
                     "IdentityAgent none", "GlobalKnownHostsFile /dev/null", "BatchMode yes"]:
            self.assertIn(flag, ssh)
        self.assertNotIn("accept-new", ssh)
        self.assertNotIn("ssh-keyscan", ssh)

    def test_apply_drift_no_mutations(self):
        p = self.root / "preflight.json"
        p.write_text('{"old":true}')
        args = SimpleNamespace(preflight=str(p), preflight_sha=m.digest(p.read_bytes()))
        with patch.object(m, "preflight", return_value={"new": True}), patch.object(m, "validate_candidate") as gate:
            with self.assertRaisesRegex(RuntimeError, "drift"):
                m.apply(args)
            gate.assert_not_called()

    def test_candidate_validation_failure_before_backup_or_mutations(self):
        p = self.root / "preflight.json"
        p.write_text('{"settings":{"public_key":"frozen"}}')
        args = SimpleNamespace(preflight=str(p), preflight_sha=m.digest(p.read_bytes()))
        with patch.object(m, "preflight", return_value={"settings": {"public_key": "frozen"}}), \
             patch.object(m, "validate_candidate", side_effect=RuntimeError("sshd rejects Match")), \
             patch.object(m, "ensure_dir") as mutation:
            with self.assertRaisesRegex(RuntimeError, "Match"):
                m.apply(args)
            mutation.assert_not_called()

    def journal(self, records, **extra):
        folder = self.root / "batch"
        folder.mkdir()
        value = {"role": "website", "created": records, "account_attempted": False, **extra}
        (folder / "journal.json").write_text(json.dumps(value))
        return folder

    def test_rollback_moves_exact_files_retains_secret(self):
        p = self.root / "generated-key"
        p.write_bytes(b"synthetic-test-key")
        folder = self.journal([{"path": str(p), "sha": m.digest(p.read_bytes())}])
        with patch.object(m, "trusted"), patch.object(m, "targets", return_value=[p]):
            m.rollback(folder)
        self.assertFalse(p.exists())
        saved = folder / "quarantine" / str(p).lstrip("/")
        self.assertEqual(saved.read_bytes(), b"synthetic-test-key")
        self.assertEqual(json.loads((folder / "journal.json").read_text())["status"], "ROLLED_BACK_PRESERVED")

    def test_rollback_drift_fails_and_preserves_file(self):
        p = self.root / "changed"
        p.write_bytes(b"changed")
        folder = self.journal([{"path": str(p), "sha": "0" * 64}])
        with patch.object(m, "trusted"), patch.object(m, "targets", return_value=[p]):
            with self.assertRaisesRegex(RuntimeError, "incomplete"):
                m.rollback(folder)
        self.assertTrue(p.exists())

    def test_rollback_rejects_journal_arbitrary_path(self):
        p = self.root / "unrelated"
        p.write_bytes(b"keep")
        folder = self.journal([{"path": str(p), "sha": m.digest(p.read_bytes())}])
        with patch.object(m, "trusted"), patch.object(m, "targets", return_value=[]):
            with self.assertRaises(RuntimeError):
                m.rollback(folder)
        self.assertEqual(p.read_bytes(), b"keep")

    def test_rollback_never_locks_other_accounts(self):
        folder = self.journal([], account_attempted=True, account_marker="ours", account_uid=42)
        with patch.object(m, "trusted"), patch.object(m.pwd, "getpwnam", return_value=SimpleNamespace(pw_gecos="theirs", pw_uid=42)), \
             patch.object(m, "run") as runner:
            with self.assertRaises(RuntimeError):
                m.rollback(folder)
            runner.assert_not_called()

    def test_rollback_owned_account_disabled_not_deleted(self):
        folder = self.journal([], account_attempted=True, account_marker="ours", account_uid=42)
        with patch.object(m, "trusted"), patch.object(m.pwd, "getpwnam", return_value=SimpleNamespace(pw_gecos="ours", pw_uid=42)), \
             patch.object(m, "run") as runner:
            m.rollback(folder)
            runner.assert_called_once_with(["/usr/sbin/usermod", "-L", "-s", "/usr/sbin/nologin", m.ACCOUNT])

    def test_run_suppresses_command_output(self):
        with patch.object(m.subprocess, "run", return_value=SimpleNamespace(returncode=1, stdout=b"secret", stderr=b"secret")):
            with self.assertRaisesRegex(RuntimeError, "^command failed: ssh-keygen$"):
                m.run(["/usr/bin/ssh-keygen"])

    def test_configs_use_frozen_reviewed_key_not_reread(self):
        with patch.object(m, "settings", side_effect=AssertionError("must not reread")):
            cfg = m.configs(SimpleNamespace(role="iot"), "ssh-ed25519 REVIEWED")
        self.assertIn(b"REVIEWED", cfg[m.AUTH][0])
        self.assertEqual(cfg[m.AUTH][1], 0o644)

    def test_directory_modes_survive_umask_077(self):
        p = self.root / "receiver/subdir"
        previous = os.umask(0o077)
        try:
            m.ensure_dir(p, 0o755)
        finally:
            os.umask(previous)
        self.assertEqual(p.stat().st_mode & 0o777, 0o755)

    def test_owned_marker_but_uid_drift_never_locks(self):
        folder = self.journal([], account_attempted=True, account_marker="ours", account_uid=42)
        with patch.object(m.pwd, "getpwnam", return_value=SimpleNamespace(pw_gecos="ours", pw_uid=99)), \
             patch.object(m, "run") as runner:
            with self.assertRaises(RuntimeError):
                m.rollback(folder)
            runner.assert_not_called()

    def test_effective_dedicated_settings_fail_closed(self):
        args = SimpleNamespace(role="iot")
        text = m.configs(args, "ssh-ed25519 REVIEWED")[m.DROPIN][0].decode()
        lines = [line.strip().split(" ", 1) for line in text.splitlines() if line.startswith("    ")]
        effective = "\n".join(k.lower() + " " + v for k, v in lines).encode()
        with patch.object(m, "run", return_value=effective):
            m.validate_effective()
        with patch.object(m, "run", return_value=effective.replace(b"disableforwarding yes", b"disableforwarding no")):
            with self.assertRaisesRegex(RuntimeError, "restrictions"):
                m.validate_effective()


if __name__ == "__main__":
    unittest.main()
