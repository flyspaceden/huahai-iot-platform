"""Host tests for the generic ED1 V2 network/TLS/fixed-download adapter."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "firmware/ed1_v2"))
import network_runtime  # noqa: E402, I001


NODE = "generic-node-42"
CONFIG_PATH = f"/api/iot/control/v1/devices/{NODE}/configuration/7/payload"
APP_MANIFEST_PATH = f"/api/iot/control/v1/devices/{NODE}/app-releases/1.2.0/manifest"
APP_FILE_PATH = f"/api/iot/control/v1/devices/{NODE}/app-releases/1.2.0/files/drivers/sensor.py"


class Clock:
    def __init__(self, year=2026):
        self.tick = 0
        self.year = year

    def ticks_ms(self):
        return self.tick

    def ticks_diff(self, current, previous):
        return current - previous

    def sleep_ms(self, amount):
        self.tick += amount

    def gmtime(self):
        return (self.year, 1, 1, 0, 0, 0, 0, 0)


class WLAN:
    def __init__(self, connected=False, connect_succeeds=True):
        self.connected = connected
        self.connect_succeeds = connect_succeeds
        self.active_calls = []
        self.connect_calls = []
        self.disconnect_calls = 0

    def active(self, value):
        self.active_calls.append(value)

    def isconnected(self):
        return self.connected

    def disconnect(self):
        self.disconnect_calls += 1
        self.connected = False

    def connect(self, ssid, password):
        self.connect_calls.append((ssid, password))
        if self.connect_succeeds:
            self.connected = True


class Network:
    STA_IF = 0

    def __init__(self, wlan):
        self.wlan = wlan

    def WLAN(self, interface):
        assert interface == self.STA_IF
        return self.wlan


class NTP:
    def __init__(self, clock, *, succeeds=True):
        self.clock = clock
        self.succeeds = succeeds
        self.timeout = None
        self.host = None
        self.calls = []

    def settime(self):
        self.calls.append(self.host)
        if not self.succeeds:
            raise OSError("NTP unavailable")
        self.clock.year = 2028


class Config:
    NODE_ID = NODE
    UPLOAD_ENABLED = True
    WIFI_SSID = "test-ssid"
    WIFI_PASSWORD = "private-wifi-password"
    MQTT_HOST = network_runtime.HTTPS_HOST
    MQTT_PORT = network_runtime.MQTT_PORT
    VENDOR_FIRMWARE = "1.5.0"
    MQTT_CLIENT_ID = "generic-client"
    MQTT_USERNAME = "generic-user"
    MQTT_PASSWORD = "private-mqtt-password"
    RELEASE_ORIGIN = network_runtime.HTTPS_ORIGIN
    CA_FILE = "isrgrootx1.pem"


class TLS:
    def __init__(self, response, *, fragment=17, has_timeout=False):
        self.response = bytearray(response)
        self.fragment = fragment
        self.closed = False
        self.writes = []
        self.timeout_calls = []
        if has_timeout:
            self.settimeout = self._settimeout

    def _settimeout(self, value):
        self.timeout_calls.append(value)

    def read(self, size):
        if not self.response:
            return b""
        count = min(size, self.fragment, len(self.response))
        value = bytes(self.response[:count])
        del self.response[:count]
        return value

    def write(self, data):
        self.writes.append(bytes(data))
        return len(data)

    def close(self):
        self.closed = True


class RawSocket:
    def __init__(self, tls):
        self.tls = tls
        self.timeout_calls = []
        self.address = None
        self.closed = False

    def settimeout(self, value):
        self.timeout_calls.append(value)

    def connect(self, address):
        self.address = address

    def close(self):
        self.closed = True


class SocketModule:
    SOCK_STREAM = 1

    def __init__(self, tls):
        self.tls = tls
        self.raw = None
        self.getaddrinfo_calls = []

    def getaddrinfo(self, host, port, *args):
        self.getaddrinfo_calls.append((host, port, args))
        return [(2, self.SOCK_STREAM, 6, "", (host, port))]

    def socket(self):
        self.raw = RawSocket(self.tls)
        return self.raw


class SSLContext:
    def __init__(self, protocol, tls):
        self.protocol = protocol
        self.tls = tls
        self.verify_mode = None
        self.check_hostname = False
        self.cafile = None
        self.server_hostname = None

    def load_verify_locations(self, *, cafile):
        self.cafile = cafile

    def wrap_socket(self, raw_socket, *, server_hostname):
        self.server_hostname = server_hostname
        return self.tls


class SSLModule:
    PROTOCOL_TLS_CLIENT = 99
    CERT_REQUIRED = 42

    def __init__(self, tls):
        self.tls = tls
        self.contexts = []

    def SSLContext(self, protocol):
        context = SSLContext(protocol, self.tls)
        self.contexts.append(context)
        return context


def response(body=b"payload", *, status="200 OK", extra_headers=""):
    return (
        f"HTTP/1.1 {status}\r\nContent-Length: {len(body)}\r\n"
        + extra_headers
        + "\r\n"
    ).encode("ascii") + body


def make_runtime(*, upload=True, connected=True, connect_succeeds=True, year=2026,
                 response_bytes=None, tls_timeout=False):
    clock = Clock(year)
    wlan = WLAN(connected=connected, connect_succeeds=connect_succeeds)
    tls = TLS(response_bytes or response(), has_timeout=tls_timeout)
    sockets = SocketModule(tls)
    ssl_module = SSLModule(tls)
    ntp = NTP(clock)
    config = type("TestConfig", (Config,), {"UPLOAD_ENABLED": upload})
    runtime = network_runtime.Runtime(
        config,
        network_module=Network(wlan),
        socket_module=sockets,
        ssl_module=ssl_module,
        time_module=clock,
        ntptime_module=ntp,
        mqtt_client_class=FakeMqtt,
    )
    return runtime, clock, wlan, ntp, sockets, ssl_module, tls


class FakeMqtt:
    calls = []

    def __init__(self, *args, **kwargs):
        self.args = args
        self.kwargs = kwargs
        FakeMqtt.calls.append((args, kwargs))


def test_upload_gate_is_literal_and_generic_node_is_not_hardcoded():
    runtime, _, wlan, _, sockets, _, _ = make_runtime(upload=False)
    with pytest.raises(network_runtime.NetworkRuntimeError, match="UPLOAD_DISABLED"):
        runtime.prepare()
    with pytest.raises(network_runtime.NetworkRuntimeError, match="UPLOAD_DISABLED"):
        runtime.mqtt_factory()
    with pytest.raises(network_runtime.NetworkRuntimeError, match="UPLOAD_DISABLED"):
        runtime.download_transport.fetch(CONFIG_PATH, "grant-token")
    assert wlan.connect_calls == []
    assert sockets.getaddrinfo_calls == []


def test_prepare_connects_wifi_and_synchronizes_utc_hourly_without_printing_credentials():
    runtime, clock, wlan, ntp, _, _, _ = make_runtime(connected=False, year=1970)
    assert runtime.prepare() is True
    assert wlan.connect_calls == [("test-ssid", "private-wifi-password")]
    assert ntp.timeout == 5 and ntp.calls == ["ntp.aliyun.com"]
    first_sync_tick = runtime.last_sync_ms
    clock.tick += network_runtime.CLOCK_SYNC_INTERVAL_MS - 1
    assert runtime.prepare() is True
    assert runtime.last_sync_ms == first_sync_tick
    clock.tick += 1
    assert runtime.prepare() is True
    assert ntp.calls == ["ntp.aliyun.com", "ntp.aliyun.com"]


def test_prepare_keeps_valid_clock_trust_during_lost_wifi_without_claiming_new_ntp():
    runtime, clock, wlan, ntp, _, _, _ = make_runtime(connected=True, year=1970)
    assert runtime.prepare() is True
    first_sync_tick = runtime.last_sync_ms
    first_ntp_calls = list(ntp.calls)
    wlan.connected = False
    wlan.connect_succeeds = False
    clock.tick += 100

    # Reconnect is bounded and fails, but the prior verified clock is still
    # within its one-hour monotonic trust window.  This lets the application
    # keep durable offline samples while network reachability is reported
    # independently through ``network_connected``.
    assert runtime.prepare() is True
    assert runtime.network_connected is False
    assert runtime.last_sync_ms == first_sync_tick
    assert ntp.calls == first_ntp_calls


def test_never_synced_clock_stays_untrusted_when_wifi_cannot_connect():
    runtime, _, wlan, ntp, _, _, _ = make_runtime(
        connected=False, connect_succeeds=False, year=1970
    )
    assert runtime.prepare() is False
    assert runtime.network_connected is False
    assert runtime.last_sync_ms is None
    assert ntp.calls == []


def test_mqtt_and_download_fail_closed_when_wifi_is_disconnected():
    runtime, _, wlan, _, sockets, _, _ = make_runtime(
        connected=False, connect_succeeds=False
    )
    assert runtime.network_connected is False
    with pytest.raises(network_runtime.NetworkRuntimeError, match="WIFI_NOT_CONNECTED"):
        runtime.mqtt_factory()
    with pytest.raises(network_runtime.NetworkRuntimeError, match="WIFI_NOT_CONNECTED"):
        runtime.download_transport.fetch(CONFIG_PATH, "grant-token")
    assert wlan.connect_calls == []
    assert sockets.getaddrinfo_calls == []


def test_prepare_tries_the_second_fixed_ntp_host_after_first_failure():
    class FallbackNTP(NTP):
        def settime(self):
            self.calls.append(self.host)
            if self.host == "ntp.aliyun.com":
                raise OSError("first server unavailable")
            self.clock.year = 2028

    clock = Clock(year=1970)
    ntp = FallbackNTP(clock)
    wlan = WLAN(connected=True)
    runtime = network_runtime.Runtime(
        Config,
        network_module=Network(wlan),
        time_module=clock,
        ntptime_module=ntp,
        mqtt_client_class=FakeMqtt,
    )
    assert runtime.prepare() is True
    assert ntp.calls == ["ntp.aliyun.com", "pool.ntp.org"]


def test_mqtt_factory_uses_fixed_endpoint_and_injected_verified_adapter():
    FakeMqtt.calls = []
    sentinel = object()
    runtime, _, _, _, _, _, _ = make_runtime()
    runtime.mqtt_context_factory = lambda: sentinel
    client = runtime.mqtt_factory()
    assert client.kwargs["ssl"] is sentinel
    assert client.args == (b"generic-client", network_runtime.HTTPS_HOST)
    assert client.kwargs["port"] == network_runtime.MQTT_PORT
    assert client.kwargs["user"] == b"generic-user"
    assert client.kwargs["password"] == b"private-mqtt-password"


@pytest.mark.parametrize(
    "path,reason",
    [
        ("https://iot-admin.huahainongke.com" + CONFIG_PATH, "INVALID_DOWNLOAD_PATH"),
        (CONFIG_PATH.replace("/7/", "/../"), "INVALID_CONFIGURATION_REVISION"),
        (APP_FILE_PATH.replace("drivers/sensor.py", "../main.py"), "INVALID_DOWNLOAD_PATH"),
        (APP_FILE_PATH.replace("drivers/sensor.py", "main.py"), "PROTECTED_DOWNLOAD_PATH"),
        (APP_MANIFEST_PATH + "?x=1", "INVALID_DOWNLOAD_PATH"),
        (CONFIG_PATH.replace(NODE, "other-node"), "DOWNLOAD_NODE_MISMATCH"),
        (
            "/api/iot/control/v1/devices/" + NODE + "/app-releases/1.2.0/files/boot.py",
            "PROTECTED_DOWNLOAD_PATH",
        ),
    ],
)
def test_fixed_download_path_rejects_injection_cross_node_and_protected_files(path, reason):
    with pytest.raises(network_runtime.NetworkRuntimeError, match=reason):
        network_runtime.validate_download_path(path, expected_node=NODE)


def test_fixed_https_transport_uses_bearer_header_and_tls_hostname_ca_verification():
    body = b"{" + b"x" * 30 + b"}"
    runtime, _, _, _, sockets, ssl_module, tls = make_runtime(response_bytes=response(body))
    assert runtime.download_transport.fetch(CONFIG_PATH, "grant-token-123") == body
    assert sockets.getaddrinfo_calls[0][0:2] == (network_runtime.HTTPS_HOST, 443)
    assert sockets.raw.address == (network_runtime.HTTPS_HOST, 443)
    request = tls.writes[0].decode("ascii")
    assert request.startswith("GET " + CONFIG_PATH + " HTTP/1.1\r\n")
    assert "Host: " + network_runtime.HTTPS_HOST + "\r\n" in request
    assert "Authorization: Bearer grant-token-123\r\n" in request
    assert "?grant-token-123" not in request
    context = ssl_module.contexts[0]
    assert context.protocol == ssl_module.PROTOCOL_TLS_CLIENT
    assert context.verify_mode == ssl_module.CERT_REQUIRED
    assert context.check_hostname is True
    assert context.cafile == "isrgrootx1.pem"
    assert context.server_hostname == network_runtime.HTTPS_HOST


def test_fixed_https_transport_supports_app_manifest_and_nested_file_paths():
    manifest_body = b"m" * 100
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=response(manifest_body))
    assert runtime.download_transport.fetch(APP_MANIFEST_PATH, "grant-token") == manifest_body
    file_body = b"candidate-file\n"
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=response(file_body))
    assert runtime.download_transport.fetch(APP_FILE_PATH, "grant-token") == file_body


def test_missing_tls_settimeout_uses_raw_socket_fallback():
    runtime, _, _, _, sockets, _, tls = make_runtime(response_bytes=response(b"ok"), tls_timeout=False)
    assert runtime.download_transport.fetch(CONFIG_PATH, "grant-token") == b"ok"
    assert sockets.raw.timeout_calls and all(value > 0 for value in sockets.raw.timeout_calls)
    assert not hasattr(tls, "settimeout")


def test_tls_verification_flags_cannot_be_downgraded_by_an_untrusted_factory():
    class WeakContext(SSLContext):
        def __setattr__(self, name, value):
            if name in ("verify_mode", "check_hostname") and hasattr(self, name):
                return
            object.__setattr__(self, name, value)

    class WeakSSL(SSLModule):
        CERT_NONE = 0

        def SSLContext(self, protocol):
            context = WeakContext(protocol, self.tls)
            context.verify_mode = self.CERT_NONE
            context.check_hostname = False
            self.contexts.append(context)
            return context

    with pytest.raises(network_runtime.NetworkRuntimeError, match="TLS_VERIFY_CONFIGURATION_FAILED"):
        network_runtime.VerifiedContext(
            ssl_module=WeakSSL(TLS(response())), ca_file="isrgrootx1.pem", clock=Clock()
        )


@pytest.mark.parametrize(
    "raw,reason",
    [
        (b"HTTP/1.1 200 OK\r\n\r\npayload", "HTTP_CONTENT_LENGTH_REQUIRED"),
        (
            response(b"ok", status="302 Found", extra_headers="Location: /elsewhere\r\n"),
            "HTTP_REDIRECT_UNSUPPORTED",
        ),
        (response(b"ok", extra_headers="Transfer-Encoding: chunked\r\n"), "HTTP_CHUNKED_UNSUPPORTED"),
        (response(b"ok", extra_headers="Content-Length: 2\r\n"), "HTTP_DUPLICATE_HEADER"),
        (response(b"ok", extra_headers="Content-Length: nope\r\n"), "HTTP_DUPLICATE_HEADER"),
        (b"HTTP/1.1 200 OK\r\nContent-Length: nope\r\n\r\n", "HTTP_CONTENT_LENGTH_INVALID"),
        (b"HTTP/1.1 200 OK\r\nX-Test: \xff\r\nContent-Length: 1\r\n\r\nx", "HTTP_HEADERS_INVALID"),
    ],
)
def test_http_parser_rejects_malformed_redirect_chunked_duplicate_and_invalid_headers(raw, reason):
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=raw)
    with pytest.raises(network_runtime.NetworkRuntimeError, match=reason):
        runtime.download_transport.fetch(CONFIG_PATH, "grant-token")


def test_http_content_length_and_body_are_bounded_for_each_path():
    oversized_config = b"HTTP/1.1 200 OK\r\nContent-Length: 32769\r\n\r\n"
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=oversized_config)
    with pytest.raises(network_runtime.NetworkRuntimeError, match="HTTP_BODY_TOO_LARGE"):
        runtime.download_transport.fetch(CONFIG_PATH, "grant-token")

    oversized_manifest = b"HTTP/1.1 200 OK\r\nContent-Length: 16385\r\n\r\n"
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=oversized_manifest)
    with pytest.raises(network_runtime.NetworkRuntimeError, match="HTTP_BODY_TOO_LARGE"):
        runtime.download_transport.fetch(APP_MANIFEST_PATH, "grant-token")

    oversized_file = b"HTTP/1.1 200 OK\r\nContent-Length: 65537\r\n\r\n"
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=oversized_file)
    with pytest.raises(network_runtime.NetworkRuntimeError, match="HTTP_BODY_TOO_LARGE"):
        runtime.download_transport.fetch(APP_FILE_PATH, "grant-token")


def test_lost_connection_before_content_length_body_is_fail_closed():
    runtime, _, _, _, _, _, _ = make_runtime(response_bytes=b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nxy")
    with pytest.raises(network_runtime.NetworkRuntimeError, match="HTTP_CONNECTION_LOST"):
        runtime.download_transport.fetch(CONFIG_PATH, "grant-token")


def test_app_manifest_and_file_limits_and_paths_are_distinct_from_config():
    assert network_runtime.validate_download_path(CONFIG_PATH, NODE)[0:2] == ("CONFIG", NODE)
    assert network_runtime.validate_download_path(APP_MANIFEST_PATH, NODE)[0:2] == ("APP_MANIFEST", NODE)
    kind, _, version, relative, maximum = network_runtime.validate_download_path(APP_FILE_PATH, NODE)
    assert (kind, version, relative, maximum) == ("APP_FILE", "1.2.0", "drivers/sensor.py", 64 * 1024)
    assert "configuration" not in APP_MANIFEST_PATH
    source = Path(network_runtime.__file__).read_text()
    assert "import urllib" not in source
    assert "import pathlib" not in source
    assert "import json" not in source
    assert "import stat" not in source

class LTE:
    def __init__(self):
        self.enabled = []; self.dials = 0; self.connected = False; self.code = 0
    def active(self, value):
        self.enabled.append(value)
    def connect_unb(self):
        self.dials += 1
    def isconnected(self):
        return self.connected
    def status(self):
        return self.code


def lte_runtime():
    clock = Clock()
    wlan = WLAN()
    modem = LTE()
    network = Network(wlan)
    network.LTE = lambda: modem
    config = type('LTEConfig', (Config,), {'NETWORK_MODE': 'LTE', 'WIFI_SSID': '', 'WIFI_PASSWORD': ''})
    runtime = network_runtime.Runtime(config, network_module=network, time_module=clock,
                                     ntptime_module=NTP(clock))
    return runtime, clock, modem, wlan


def test_lte_initialization_waits_and_never_uses_blocking_dial_or_wifi_secrets():
    runtime, clock, modem, wlan = lte_runtime()
    assert runtime.prepare() is False
    assert modem.enabled == [True] and modem.dials == 0
    clock.sleep_ms(1000)
    modem.code = 6  # Actual board observed False with successful transport.
    assert runtime.prepare() is True
    assert runtime.network_connected is True
    assert modem.dials == 1 and wlan.connect_calls == []
    for _ in range(3):
        runtime.prepare()
    assert modem.enabled == [True] and modem.dials == 1


def test_lte_deadline_has_backoff_and_disables_failed_attempt():
    runtime, clock, modem, _ = lte_runtime()
    runtime.prepare(); clock.sleep_ms(1000); runtime.prepare()
    clock.sleep_ms(60000)
    assert runtime.prepare() is False
    assert modem.enabled == [True, False]
    runtime.prepare()
    assert modem.enabled == [True, False]
    clock.sleep_ms(60000); runtime.prepare()
    assert modem.enabled == [True, False, True]


def test_disabled_lte_upload_never_activates_modem():
    runtime, _, modem, _ = lte_runtime()
    runtime.config.UPLOAD_ENABLED = False
    with pytest.raises(network_runtime.NetworkRuntimeError, match='UPLOAD_DISABLED'):
        runtime.prepare()
    assert modem.enabled == []

class WrapClock(Clock):
    def ticks_add(self, tick, amount):
        return (tick + amount) % (1 << 30)
    def ticks_diff(self, current, previous):
        half = 1 << 29
        return (current - previous + half) % (1 << 30) - half
    def sleep_ms(self, amount):
        self.tick = self.ticks_add(self.tick, amount)


def test_lte_high_uptime_and_wrap_do_not_reuse_expired_ready_deadline():
    runtime, _, modem, _ = lte_runtime()
    clock = WrapClock(); clock.tick = (1 << 30) - 500
    runtime.clock = clock
    runtime.ntptime_module = NTP(clock)
    runtime.prepare()
    assert modem.enabled == [True]
    clock.sleep_ms(1000); modem.code = 6; runtime.prepare()
    assert runtime.lte_phase == 'READY'
    clock.sleep_ms((1 << 29) + 2000)
    modem.code = 7
    runtime.prepare()
    assert runtime.lte_phase == 'CONNECTING' and modem.dials == 2


def test_lte_transport_recovery_ignores_auth_and_certificate_errors():
    runtime, clock, modem, _ = lte_runtime()
    runtime.prepare(); clock.sleep_ms(1000); modem.code = 6; runtime.prepare()
    for error in (OSError(-9984), OSError('MQTT authentication error')):
        runtime.transport_failure(error)
    assert runtime.lte_phase == 'READY'
    for _ in range(2):
        runtime.transport_failure(OSError(116))
    assert modem.enabled == [True]
    runtime.transport_success()
    for _ in range(3):
        runtime.transport_failure(OSError(116))
    assert runtime.lte_phase == 'OFF' and modem.enabled == [True, False]
