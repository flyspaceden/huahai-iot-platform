import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "stage_b_transport", Path(__file__).resolve().parents[1] / "scripts/mqtt_stage_b_transport.py"
)
transport = importlib.util.module_from_spec(spec)
spec.loader.exec_module(transport)


def test_hosts_preserves_all_existing_bytes_and_is_idempotent():
    before = b"127.0.0.1 localhost\n::1 localhost\n172.17.228.114 website"
    after = transport.prepare_hosts(before)
    assert after == before + b"\n" + transport.HOST_ENTRY
    assert transport.prepare_hosts(after) == after


@pytest.mark.parametrize("ip", ["127.0.0.1", "8.163.16.32", "::1"])
def test_hosts_refuses_existing_conflicting_alias(ip):
    with pytest.raises(ValueError, match="CONFLICT"):
        transport.prepare_hosts(f"{ip} IOT-ADMIN.HUAHAINONGKE.COM. other\n".encode())


def test_hosts_refuses_duplicate_mapping():
    with pytest.raises(ValueError, match="CONFLICT"):
        transport.prepare_hosts(transport.HOST_ENTRY * 2)
    with pytest.raises(ValueError, match="CONFLICT"):
        transport.prepare_hosts(
            f"{transport.PRIVATE_IP} {transport.HOSTNAME} {transport.HOSTNAME}\n".encode()
        )


def test_hosts_ignores_comment_but_refuses_unowned_alias_line():
    old = f"{transport.PRIVATE_IP} another {transport.HOSTNAME} # existing\n".encode()
    with pytest.raises(ValueError, match="CONFLICT"):
        transport.prepare_hosts(old)
    assert transport.prepare_hosts(f"# {transport.HOSTNAME}\n".encode()).endswith(transport.HOST_ENTRY)


def original_env():
    return (
        b"HUAI_ENV=test\nHUAI_ALLOW_TEST_SOURCE=true\nHUAI_MQTT_ENABLED=true\n"
        + "".join(f"{k}={v}\n" for k, v in transport.OLD_TRANSPORT.items()).encode()
        + b'HUAI_POSTGRES_DSN="host=127.0.0.1 user=restricted"\n'
        + b"HUAI_MQTT_INGEST_PASSWORD_FILE=/private/existing.password\n"
    )


def test_only_three_transport_lines_change():
    old = original_env()
    new = transport.prepare_service_environment(old)
    expected = old
    for key, old_value in transport.OLD_TRANSPORT.items():
        expected = expected.replace(
            f"{key}={old_value}".encode(), f"{key}={transport.NEW_TRANSPORT[key]}".encode()
        )
    assert new == expected
    assert b"HUAI_ENV=test\nHUAI_ALLOW_TEST_SOURCE=true" in new
    assert b"PASSWORD_FILE=/private/existing.password" in new
    with pytest.raises(ValueError, match="DRIFT"):
        transport.prepare_service_environment(new)


@pytest.mark.parametrize(
    "extra",
    [
        b"HUAI_MQTT_HOST=localhost\n",
        b"export HUAI_MQTT_HOST=evil\n",
        b" HUAI_MQTT_HOST = evil\n",
    ],
)
def test_duplicate_or_shell_transport_is_rejected(extra):
    with pytest.raises(ValueError):
        transport.prepare_service_environment(original_env() + extra)


@pytest.mark.parametrize(
    "prefix",
    [
        b'OTHER="first\nHUAI_MQTT_HOST=localhost\nlast"\n',
        b"OTHER=value\\\nHUAI_MQTT_HOST=localhost\n",
        b"OTHER='first\nHUAI_MQTT_HOST=localhost\nlast'\n",
    ],
)
def test_multiline_values_and_continuations_are_rejected(prefix):
    remainder = original_env().replace(b"HUAI_MQTT_HOST=localhost\n", b"")
    with pytest.raises(ValueError, match="SYNTAX"):
        transport.prepare_service_environment(prefix + remainder)


def test_missing_transport_rejected():
    with pytest.raises(ValueError, match="INCOMPLETE"):
        transport.prepare_service_environment(original_env().replace(b"HUAI_MQTT_PORT=18883\n", b""))


@pytest.mark.parametrize("bad", [b"\x00", b"x" * (1024 * 1024 + 1)])
def test_invalid_input_rejected(bad):
    with pytest.raises(ValueError):
        transport.prepare_hosts(bad)
    with pytest.raises(ValueError):
        transport.prepare_service_environment(bad)
