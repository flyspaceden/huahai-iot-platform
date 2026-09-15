import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


@pytest.fixture
def probe():
    path = Path(__file__).resolve().parents[1] / 'firmware/ed1_v1/tls_test.py'
    spec = importlib.util.spec_from_file_location('tls_probe_test', path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_tls_verification_and_cleanup(probe):
    raw, wrapped, context = Mock(), Mock(), Mock()
    context.wrap_socket.return_value = wrapped
    probe.ssl = SimpleNamespace(SSLContext=Mock(return_value=context),
                                PROTOCOL_TLS_CLIENT=2, CERT_REQUIRED=2)
    probe.socket = SimpleNamespace(socket=Mock(return_value=raw), AF_INET=2,
                                   SOCK_STREAM=1, getaddrinfo=Mock(return_value=[(None, ('host', 8883))]))
    probe.connect_tls()
    assert context.verify_mode == 2
    context.load_verify_locations.assert_called_once_with(cafile='isrgrootx1.pem')
    context.wrap_socket.assert_called_once_with(raw, server_hostname=probe.HOST)
    wrapped.close.assert_called_once()
    raw.settimeout.assert_called_once_with(10)


def test_failed_tls_closes_socket_no_fallback(probe):
    raw, context = Mock(), Mock()
    context.wrap_socket.side_effect = OSError('verification failed')
    probe.ssl = SimpleNamespace(SSLContext=Mock(return_value=context),
                                PROTOCOL_TLS_CLIENT=2, CERT_REQUIRED=2)
    probe.socket = SimpleNamespace(socket=Mock(return_value=raw), AF_INET=2,
                                   SOCK_STREAM=1, getaddrinfo=Mock(return_value=[(None, ('host', 8883))]))
    with pytest.raises(OSError): probe.connect_tls()
    raw.close.assert_called_once()
    assert context.wrap_socket.call_count == 1


def test_offline_never_connects(probe, monkeypatch, capsys):
    monkeypatch.setitem(__import__('sys').modules, 'network',
                        SimpleNamespace(STA_IF=0, WLAN=lambda _: SimpleNamespace(isconnected=lambda: False)))
    probe.connect_tls = Mock()
    probe.run()
    probe.connect_tls.assert_not_called()
    assert 'WIFI_NOT_CONNECTED' in capsys.readouterr().out
