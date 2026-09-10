"""Static configuration contract; deliberately no host or Docker mutations."""

from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]


def directives(name):
    return [
        line.split(None, 1)
        for raw in (ROOT / "deploy/mqtt" / name).read_text().splitlines()
        if (line := raw.strip()) and not line.startswith("#")
    ]


def test_only_certificate_directives_change():
    old = directives("mosquitto-step1.conf")
    new = directives("mosquitto-stage-b.conf")
    changed = {"cafile", "certfile", "keyfile"}
    assert [v for v in old if v[0] not in changed] == [v for v in new if v[0] not in changed]


def test_tls_one_way_and_current():
    entries = directives("mosquitto-stage-b.conf")
    values = dict(entries)
    assert values["certfile"] == "/mosquitto/certs/current/fullchain.pem"
    assert values["keyfile"] == "/mosquitto/certs/current/privkey.pem"
    assert values["require_certificate"] == "false"
    assert values["tls_version"] == "tlsv1.2"
    assert not {"cafile", "capath", "psk_file", "include_dir"} & values.keys()
    assert [v for k, v in entries if k == "listener"] == ["8883"]
    assert "18883" not in values.values()


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("allow_anonymous", "false"),
        ("retain_available", "false"),
        ("plugin", "/usr/lib/mosquitto_dynamic_security.so"),
        ("plugin_opt_config_file", "/mosquitto/data/dynamic-security.json"),
        ("max_connections", "32"),
        ("max_inflight_messages", "20"),
        ("max_queued_messages", "2000"),
        ("max_queued_bytes", "8388608"),
        ("message_size_limit", "4096"),
        ("max_packet_size", "8192"),
        ("memory_limit", "67108864"),
        ("persistence", "true"),
        ("persistence_location", "/mosquitto/data/"),
        ("autosave_interval", "30"),
        ("persistent_client_expiration", "7d"),
        ("log_dest", "stdout"),
    ],
)
def test_frozen_controls(key, expected):
    assert dict(directives("mosquitto-stage-b.conf"))[key] == expected


def test_no_ambiguous_duplicate_directives():
    entries = directives("mosquitto-stage-b.conf")
    keys = [k for k, _ in entries if k != "log_type"]
    assert len(set(keys)) == len(keys)
    assert [v for k, v in entries if k == "log_type"] == ["error", "warning"]


def test_contract_keeps_network_and_bootstrap_explicit():
    text = (ROOT / "docs/MQTT_STAGE_B_CONFIG_CONTRACT.md").read_text()
    for value in (
        "172.17.228.115:8883:8883",
        "iot-admin.huahainongke.com:8883",
        "/etc/ssl/certs/ca-certificates.crt",
        "CertificateRotation.install",
        "v2.0.22/man/mosquitto.conf.5.xml",
        "未修改 hosts",
    ):
        assert value in text
