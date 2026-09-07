"""Static deployment contracts; does not imply systemd has been installed."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "deploy/mqtt"


def test_separate_users_environments_and_no_inline_password():
    ingest = (ROOT / "huahai-mqtt-ingest.service").read_text()
    provision = (ROOT / "huahai-mqtt-provision.service").read_text()
    expiry = (ROOT / "huahai-mqtt-expiry.service").read_text()
    assert "User=huahai-mqtt-ingest" in ingest
    assert "User=huahai-mqtt-provisioner" in provision
    assert "EnvironmentFile=/etc/huahai-mqtt/approval-provisioner.env" in provision
    assert "EnvironmentFile=/etc/huahai-mqtt/provisioner.env" in expiry
    for service in (ingest, provision):
        assert "--password-file " in service and "--password " not in service
        assert "--ca-file " in service
        assert "ProtectSystem=strict" in service
        assert "NoNewPrivileges=true" in service and "UMask=0077" in service
    assert "StateDirectory=huahai-mqtt-provisioner" in provision
    assert "StateDirectoryMode=0700" in provision
    assert "Restart=on-failure" in ingest


def test_timer_uses_inactive_interval_and_local_broker_stays_private():
    timer = (ROOT / "huahai-mqtt-provision.timer").read_text()
    assert "OnUnitInactiveSec=5s" in timer
    assert "Unit=huahai-mqtt-provision.service" in timer
    assert "127.0.0.1:18883:8883" in (ROOT / "compose.yaml").read_text()


def test_cloud_proxy_is_separate_tls_passthrough_candidate():
    candidate = (ROOT / "nginx-stream-8883.conf.example").read_text()
    assert "listen 8883;" in candidate
    assert "proxy_pass 172.17.228.115:8883;" in candidate
    assert "listen 10011" not in candidate
    assert "ssl_certificate" not in candidate
    assert "limit_conn huahai_mqtt_total 24;" in candidate
