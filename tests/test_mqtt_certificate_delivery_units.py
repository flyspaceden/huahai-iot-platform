from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_receiver_wrapper_rejects_commands_bounds_stdin_and_clears_environment():
    wrapper = (ROOT / "scripts/mqtt_certificate_receive_wrapper.sh").read_text()
    entry = (ROOT / "scripts/mqtt_certificate_ssh_entry.sh").read_text()
    assert "SSH_ORIGINAL_COMMAND" in wrapper and "SSH_ORIGINAL_COMMAND" in entry
    assert "/usr/bin/flock -n" in wrapper
    assert "180s" in wrapper and "--kill-after=10s" in wrapper
    assert "/usr/bin/env -i PATH=/usr/bin:/bin" in wrapper
    assert ".venv/bin/python -I" in wrapper
    assert "/usr/bin/sudo -n -- /opt/huahai-mqtt-certificate/mqtt_certificate_receive_wrapper.sh" in entry


def test_sync_check_timers_are_independent_and_report_failures():
    base = ROOT / "deploy/mqtt"
    for action in ("sync", "check"):
        service = (base / f"huahai-mqtt-certificate-{action}.service").read_text()
        timer = (base / f"huahai-mqtt-certificate-{action}.timer").read_text()
        assert "OnFailure=huahai-mqtt-certificate-alert@%n.service" in service
        assert "TimeoutStartSec=170" in service
        assert "OnUnitInactiveSec=1h" in timer
        assert "UMask=0077" in service and "NoNewPrivileges=true" in service
    sender = (base / "huahai-mqtt-certificate-sync.service").read_text()
    assert "/usr/bin/python3.11 -I" in sender
    hook = (base / "certbot-mqtt-deploy-hook.sh").read_text()
    assert "RENEWED_LINEAGE" in hook and "iot-admin.huahainongke.com" in hook
    assert "systemctl start huahai-mqtt-certificate-sync.service" in hook


def test_strict_units_only_allow_precreated_exact_lock_paths():
    base = ROOT / "deploy/mqtt"
    rules = (base / "huahai-mqtt-certificate.tmpfiles.conf").read_text()
    for action, lock in [("sync", "sync"), ("check", "receiver")]:
        path = f"/run/huahai-mqtt-certificate-{lock}.lock"
        unit = (base / f"huahai-mqtt-certificate-{action}.service").read_text()
        assert f"AssertPathExists={path}" in unit
        writable = (
            next(line for line in unit.splitlines() if line.startswith("ReadWritePaths="))
            .split("=", 1)[1]
            .split()
        )
        assert path in writable and "/run" not in writable and "/run/lock" not in writable
        assert f"f {path} 0600 root root -" in rules
