"""Bounded, generic ED1 V2 Wi-Fi/MQTT/HTTPS runtime adapter.

This module is the network boundary for the V2 application.  It deliberately
does not import ``urllib``, ``pathlib`` or a JSON client, and it does not know
the identity of any particular gateway.  MQTT uses the already reviewed V1
``Client`` adapter; HTTPS uses the same TLS verification and raw-socket timeout
fallback, with a small HTTP parser that accepts only the fixed Huahai origin.

``UPLOAD_ENABLED`` is an explicit commissioning gate.  It must be the literal
boolean ``True`` before Wi-Fi preparation, MQTT construction, or a download.
No method prints credentials, makes UART calls, resets the board, follows a
redirect, or accepts chunked/unbounded HTTP responses.
"""

try:
    from wifi_runtime import Client as _V1Client
except ImportError:  # pragma: no cover - exercised by board bundle, not host
    _V1Client = None


HTTPS_HOST = "iot-admin.huahainongke.com"
HTTPS_PORT = 443
HTTPS_ORIGIN = "https://" + HTTPS_HOST
MQTT_HOST = HTTPS_HOST
MQTT_PORT = 8883
DEFAULT_CA_FILE = "isrgrootx1.pem"
NTP_HOSTS = ("ntp.aliyun.com", "pool.ntp.org")

MAX_NODE_LENGTH = 64
MAX_VERSION_LENGTH = 32
MAX_PATH_LENGTH = 512
MAX_RELATIVE_FILE_PATH_LENGTH = 160
MAX_GRANT_LENGTH = 512
MAX_HTTP_HEADER_BYTES = 4096
MAX_HTTP_HEADER_LINES = 64
MAX_HTTP_LINE_BYTES = 1024
MAX_HTTP_READ_CHUNK = 2048
HTTP_TIMEOUT_MS = 10000
WIFI_TIMEOUT_MS = 20000
NTP_TIMEOUT_SECONDS = 5
CLOCK_SYNC_INTERVAL_MS = 60 * 60 * 1000
MIN_VALID_YEAR = 2026
MAX_VALID_YEAR = 2035
MAX_CONFIG_BYTES = 32 * 1024
MAX_PACKAGE_MANIFEST_BYTES = 16 * 1024
MAX_PACKAGE_FILE_BYTES = 64 * 1024
MAX_COUNTER = (1 << 63) - 1

_PROTECTED_BASENAMES = (
    "main.py",
    "boot.py",
    "factory.py",
    "credentials.py",
    "device_config.py",
    "queue.py",
    "mqtt_queue.py",
    "telemetry_queue.py",
    "telemetry-queue.json",
)


class NetworkRuntimeError(OSError):
    """Stable, non-secret failure from the bounded network boundary."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        OSError.__init__(self, reason_code)


def _fail(reason):
    raise NetworkRuntimeError(reason)


def _safe_node(value):
    if type(value) is not str or not 1 <= len(value) <= MAX_NODE_LENGTH:
        _fail("INVALID_NODE")
    if not _is_token(value):
        _fail("INVALID_NODE")
    return value


def _safe_version(value):
    if type(value) is not str or not 1 <= len(value) <= MAX_VERSION_LENGTH or not _is_token(value):
        _fail("INVALID_RELEASE_VERSION")
    return value


def _safe_ascii(value, reason, maximum, pattern=None):
    if type(value) is not str or not 1 <= len(value) <= maximum:
        _fail(reason)
    if not _is_printable_ascii(value):
        _fail(reason)
    if pattern is not None and not pattern(value):
        _fail(reason)
    return value


def _safe_config_text(value, reason, maximum):
    if type(value) is not str or not 1 <= len(value) <= maximum:
        _fail(reason)
    if "\r" in value or "\n" in value or "\x00" in value:
        _fail(reason)
    return value


def _safe_grant(value):
    return _safe_ascii(value, "INVALID_DOWNLOAD_GRANT", MAX_GRANT_LENGTH, _is_visible_ascii)


def _safe_decimal(value, reason):
    if type(value) is not str or not 1 <= len(value) <= 19 or value[0] == "0":
        _fail(reason)
    if any(character < "0" or character > "9" for character in value):
        _fail(reason)
    try:
        number = int(value)
    except (TypeError, ValueError):
        _fail(reason)
    if number < 1 or number > MAX_COUNTER:
        _fail(reason)
    return number


def _is_ascii(value):
    return all(ord(character) < 128 for character in value)


def _is_printable_ascii(value):
    return all(32 <= ord(character) <= 126 for character in value)


def _is_visible_ascii(value):
    return all(33 <= ord(character) <= 126 for character in value)


def _is_token(value):
    if not value or not _is_ascii(value):
        return False
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        return False
    for character in value[1:]:
        if not (
            ("A" <= character <= "Z")
            or ("a" <= character <= "z")
            or ("0" <= character <= "9")
            or character in "_.:-"
        ):
            return False
    return True


def _validate_relative_file_path(value):
    if type(value) is not str or not 1 <= len(value) <= MAX_RELATIVE_FILE_PATH_LENGTH:
        _fail("INVALID_DOWNLOAD_PATH")
    if (
        not _is_ascii(value)
        or value.startswith("/")
        or "\\" in value
        or "\x00" in value
        or ".." in value
        or not value.endswith(".py")
    ):
        _fail("INVALID_DOWNLOAD_PATH")
    parts = value.split("/")
    if not parts:
        _fail("INVALID_DOWNLOAD_PATH")
    for part in parts:
        if not part or part in (".", "..") or not _is_path_component(part):
            _fail("INVALID_DOWNLOAD_PATH")
    if parts[-1] in _PROTECTED_BASENAMES:
        _fail("PROTECTED_DOWNLOAD_PATH")
    return value


def _is_path_component(value):
    if not value or not _is_ascii(value):
        return False
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or ("0" <= first <= "9")):
        return False
    return all(
        ("A" <= character <= "Z")
        or ("a" <= character <= "z")
        or ("0" <= character <= "9")
        or character in "_.-"
        for character in value[1:]
    )


def _is_header_name(value):
    if not value or not _is_ascii(value):
        return False
    allowed = "!#$%&'*+-.^_`|~"
    return all(
        ("A" <= character <= "Z")
        or ("a" <= character <= "z")
        or ("0" <= character <= "9")
        or character in allowed
        for character in value
    )


def _is_three_digits(value):
    return type(value) is str and len(value) == 3 and all("0" <= character <= "9" for character in value)


def _parse_content_length(value):
    if value == "0":
        return 0
    return _safe_decimal(value, "HTTP_CONTENT_LENGTH_INVALID")


def validate_download_path(path, expected_node=None):
    """Validate an exact CONFIG/APP fixed path and return its body limit.

    The return value is ``(kind, node, version_or_revision, relative_file,
    maximum_body_bytes)``.  No URL parser is used because the origin and path
    grammar are intentionally fixed rather than caller-selected.
    """

    if type(path) is not str or not 1 <= len(path) <= MAX_PATH_LENGTH:
        _fail("INVALID_DOWNLOAD_PATH")
    if not _is_ascii(path) or "\r" in path or "\n" in path or "\x00" in path:
        _fail("INVALID_DOWNLOAD_PATH")
    parts = path.split("/")
    if len(parts) < 10 or parts[:6] != ["", "api", "iot", "control", "v1", "devices"]:
        _fail("INVALID_DOWNLOAD_PATH")
    node = _safe_node(parts[6])
    if expected_node is not None and node != _safe_node(expected_node):
        _fail("DOWNLOAD_NODE_MISMATCH")
    if parts[7] == "configuration" and len(parts) == 10 and parts[9] == "payload":
        revision = _safe_decimal(parts[8], "INVALID_CONFIGURATION_REVISION")
        return "CONFIG", node, revision, None, MAX_CONFIG_BYTES
    if parts[7] != "app-releases" or len(parts) < 10:
        _fail("INVALID_DOWNLOAD_PATH")
    version = _safe_version(parts[8])
    if len(parts) == 10 and parts[9] == "manifest":
        return "APP_MANIFEST", node, version, None, MAX_PACKAGE_MANIFEST_BYTES
    if len(parts) >= 11 and parts[9] == "files":
        relative = "/".join(parts[10:])
        _validate_relative_file_path(relative)
        return "APP_FILE", node, version, relative, MAX_PACKAGE_FILE_BYTES
    _fail("INVALID_DOWNLOAD_PATH")


def _ticks_ms(clock):
    method = getattr(clock, "ticks_ms", None)
    if not callable(method):
        _fail("CLOCK_TICKS_UNAVAILABLE")
    return method()


def _ticks_diff(clock, current, previous):
    method = getattr(clock, "ticks_diff", None)
    if not callable(method):
        _fail("CLOCK_TICKS_UNAVAILABLE")
    return method(current, previous)


def _sleep_ms(clock, amount):
    method = getattr(clock, "sleep_ms", None)
    if not callable(method):
        _fail("CLOCK_SLEEP_UNAVAILABLE")
    method(amount)


def _quiet_call(method):
    if callable(method):
        try:  # noqa: SIM105 - cleanup must not mask the primary failure
            method()
        except Exception:
            pass


class _BoundedTLSStream:
    """Small exact-read/write wrapper with V1's TLS/raw timeout fallback."""

    def __init__(self, tls_socket, raw_socket, clock, timeout_ms=HTTP_TIMEOUT_MS):
        self.sock = tls_socket
        self.raw_socket = raw_socket
        self.clock = clock
        self.timeout_ms = timeout_ms
        self.timeout_socket = (
            tls_socket if callable(getattr(tls_socket, "settimeout", None)) else raw_socket
        )
        if not callable(getattr(self.timeout_socket, "settimeout", None)):
            _fail("TLS_TIMEOUT_CONTROL_UNAVAILABLE")
        self.started = _ticks_ms(clock)

    def _remaining_seconds(self):
        remaining = self.timeout_ms - _ticks_diff(self.clock, _ticks_ms(self.clock), self.started)
        if remaining <= 0:
            _fail("HTTP_TIMEOUT")
        return remaining / 1000

    def _read(self, size):
        if type(size) is not int or not 0 <= size <= MAX_HTTP_READ_CHUNK:
            _fail("HTTP_READ_SIZE_INVALID")
        while True:
            try:
                self.timeout_socket.settimeout(self._remaining_seconds())
                value = self.sock.read(size)
            except NetworkRuntimeError:
                raise
            except Exception as error:
                raise NetworkRuntimeError("HTTP_CONNECTION_LOST") from error
            if value is None:
                _sleep_ms(self.clock, 5)
                continue
            break
        if type(value) is not bytes:
            try:
                value = bytes(value)
            except Exception as error:
                raise NetworkRuntimeError("HTTP_RESPONSE_INVALID") from error
        if len(value) > size:
            _fail("HTTP_RESPONSE_INVALID")
        if not value:
            _fail("HTTP_CONNECTION_LOST")
        return value

    def read_exact(self, size):
        if type(size) is not int or size < 0:
            _fail("HTTP_READ_SIZE_INVALID")
        data = bytearray()
        while len(data) < size:
            data.extend(self._read(min(MAX_HTTP_READ_CHUNK, size - len(data))))
        return bytes(data)

    def write_all(self, data):
        if type(data) is not bytes:
            _fail("HTTP_REQUEST_INVALID")
        offset = 0
        while offset < len(data):
            try:
                self.timeout_socket.settimeout(self._remaining_seconds())
                count = self.sock.write(data[offset:])
            except NetworkRuntimeError:
                raise
            except Exception as error:
                raise NetworkRuntimeError("HTTP_CONNECTION_LOST") from error
            if type(count) is not int or count <= 0 or count > len(data) - offset:
                _fail("HTTP_CONNECTION_LOST")
            offset += count

    def close(self):
        _quiet_call(getattr(self.sock, "close", None))
        if self.raw_socket is not self.sock:
            _quiet_call(getattr(self.raw_socket, "close", None))


class VerifiedContext:
    """Factory SSLContext with mandatory CA and certificate verification."""

    def __init__(self, ssl_module=None, ca_file=DEFAULT_CA_FILE, clock=None, stream_factory=None):
        if ssl_module is None:
            try:
                import ssl as ssl_module
            except ImportError as error:  # pragma: no cover - board dependent
                raise NetworkRuntimeError("TLS_ADAPTER_UNAVAILABLE") from error
        self.ssl_module = ssl_module
        if not hasattr(ssl_module, "SSLContext") or not hasattr(ssl_module, "CERT_REQUIRED"):
            _fail("TLS_ADAPTER_UNAVAILABLE")
        protocol = getattr(ssl_module, "PROTOCOL_TLS_CLIENT", None)
        if protocol is None:
            _fail("TLS_VERIFY_UNAVAILABLE")
        try:
            context = ssl_module.SSLContext(protocol)
            context.verify_mode = ssl_module.CERT_REQUIRED
            if hasattr(context, "check_hostname"):
                context.check_hostname = True
            context.load_verify_locations(cafile=ca_file)
        except NetworkRuntimeError:
            raise
        except Exception as error:
            raise NetworkRuntimeError("TLS_VERIFY_CONFIGURATION_FAILED") from error
        if not hasattr(context, "verify_mode") or context.verify_mode != ssl_module.CERT_REQUIRED:
            _fail("TLS_VERIFY_CONFIGURATION_FAILED")
        if hasattr(context, "check_hostname") and context.check_hostname is not True:
            _fail("TLS_VERIFY_CONFIGURATION_FAILED")
        self.context = context
        self.clock = clock
        self.stream_factory = stream_factory or _BoundedTLSStream

    def wrap_socket(self, raw_socket, server_hostname):
        if server_hostname != HTTPS_HOST:
            _fail("TLS_HOSTNAME_NOT_ALLOWED")
        try:
            wrapped = self.context.wrap_socket(raw_socket, server_hostname=server_hostname)
        except NetworkRuntimeError:
            raise
        except Exception as error:
            raise NetworkRuntimeError("TLS_HANDSHAKE_FAILED") from error
        try:
            if self.clock is None:
                # A caller that uses this public factory outside Runtime must
                # supply a clock; it is otherwise impossible to bound HTTP I/O.
                _fail("CLOCK_TICKS_UNAVAILABLE")
            return self.stream_factory(wrapped, raw_socket, self.clock, HTTP_TIMEOUT_MS)
        except NetworkRuntimeError:
            _quiet_call(getattr(wrapped, "close", None))
            raise
        except Exception as error:
            _quiet_call(getattr(wrapped, "close", None))
            raise NetworkRuntimeError("TLS_STREAM_INVALID") from error


class FixedHTTPSDownloadTransport:
    """Token-scoped fixed-origin GET transport for CONFIG and APP_RELEASE."""

    def __init__(
        self,
        runtime,
        *,
        socket_module=None,
        ssl_module=None,
        clock=None,
        context_factory=None,
    ):
        self.runtime = runtime
        self.socket_module = socket_module
        self.ssl_module = ssl_module
        self.clock = clock
        self.context_factory = context_factory

    def _connect(self):
        socket_module = self.socket_module
        if socket_module is None:
            try:
                import socket as socket_module
            except ImportError as error:  # pragma: no cover - board dependent
                raise NetworkRuntimeError("HTTP_SOCKET_UNAVAILABLE") from error
        try:
            infos = socket_module.getaddrinfo(HTTPS_HOST, HTTPS_PORT, 0, socket_module.SOCK_STREAM)
        except TypeError:
            try:
                infos = socket_module.getaddrinfo(HTTPS_HOST, HTTPS_PORT)
            except Exception as error:
                raise NetworkRuntimeError("HTTP_DNS_FAILED") from error
        except Exception as error:
            raise NetworkRuntimeError("HTTP_DNS_FAILED") from error
        if not infos:
            _fail("HTTP_DNS_FAILED")
        address = infos[0][-1]
        try:
            raw_socket = socket_module.socket()
        except Exception as error:
            raise NetworkRuntimeError("HTTP_SOCKET_UNAVAILABLE") from error
        try:
            if not callable(getattr(raw_socket, "settimeout", None)):
                _fail("HTTP_SOCKET_TIMEOUT_UNAVAILABLE")
            raw_socket.settimeout(HTTP_TIMEOUT_MS / 1000)
            try:
                raw_socket.connect(address)
            except OSError as error:
                callback = getattr(self.runtime, "transport_failure", None)
                if callable(callback):
                    callback(error)
                raise
            if self.context_factory is not None:
                context = self.context_factory()
            else:
                context = VerifiedContext(
                    ssl_module=self.ssl_module,
                    ca_file=self.runtime.ca_file,
                    clock=self.clock,
                )
            wrapped = context.wrap_socket(raw_socket, HTTPS_HOST)
            recovered = getattr(self.runtime, "transport_success", None)
            if callable(recovered):
                recovered()
            return wrapped
        except NetworkRuntimeError:
            _quiet_call(getattr(raw_socket, "close", None))
            raise
        except Exception as error:
            _quiet_call(getattr(raw_socket, "close", None))
            raise NetworkRuntimeError("HTTP_CONNECT_FAILED") from error

    @staticmethod
    def _parse_headers(stream):
        header = bytearray()
        while b"\r\n\r\n" not in header:
            if len(header) >= MAX_HTTP_HEADER_BYTES:
                _fail("HTTP_HEADERS_TOO_LARGE")
            # Read one byte at the framing boundary so the header parser never
            # consumes the first bytes of the bounded content-length body.
            header.extend(stream.read_exact(1))
        marker = header.find(b"\r\n\r\n")
        if marker < 0:
            _fail("HTTP_HEADERS_INVALID")
        if marker + 4 != len(header):
            _fail("HTTP_RESPONSE_INVALID")
        raw_header = bytes(header[:marker])
        try:
            text = raw_header.decode("ascii")
        except UnicodeDecodeError as error:
            raise NetworkRuntimeError("HTTP_HEADERS_INVALID") from error
        lines = text.split("\r\n")
        if not 1 <= len(lines) <= MAX_HTTP_HEADER_LINES:
            _fail("HTTP_HEADERS_INVALID")
        status = lines[0].split(" ", 2)
        if len(status) < 2 or status[0] not in ("HTTP/1.0", "HTTP/1.1"):
            _fail("HTTP_STATUS_INVALID")
        if not _is_three_digits(status[1]):
            _fail("HTTP_STATUS_INVALID")
        try:
            status_code = int(status[1])
        except ValueError:
            _fail("HTTP_STATUS_INVALID")
        headers = {}
        for line in lines[1:]:
            if not line or line[0] in " \t" or ":" not in line:
                _fail("HTTP_HEADERS_INVALID")
            if len(line) > MAX_HTTP_LINE_BYTES:
                _fail("HTTP_HEADERS_TOO_LARGE")
            name, value = line.split(":", 1)
            if not _is_header_name(name):
                _fail("HTTP_HEADERS_INVALID")
            name = name.lower()
            if name in headers:
                _fail("HTTP_DUPLICATE_HEADER")
            value = value.strip(" \t")
            if "\r" in value or "\n" in value or "\x00" in value:
                _fail("HTTP_HEADERS_INVALID")
            headers[name] = value
        if "transfer-encoding" in headers:
            _fail("HTTP_CHUNKED_UNSUPPORTED")
        if "location" in headers:
            _fail("HTTP_REDIRECT_UNSUPPORTED")
        content_length = headers.get("content-length")
        if content_length is None:
            _fail("HTTP_CONTENT_LENGTH_REQUIRED")
        content_length = _parse_content_length(content_length)
        return status_code, content_length

    def fetch(self, path, grant):
        self.runtime._require_upload_enabled()
        self.runtime._require_network_connected()
        kind, node, version_or_revision, relative, maximum = validate_download_path(
            path, expected_node=self.runtime.node_id
        )
        grant = _safe_grant(grant)
        # The request is built from validated ASCII fields only.  The token is
        # intentionally sent in this header and never appears in a URL or log.
        request = (
            "GET "
            + path
            + " HTTP/1.1\r\nHost: "
            + HTTPS_HOST
            + "\r\nAuthorization: Bearer "
            + grant
            + "\r\nAccept: application/octet-stream\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        if len(request) > MAX_HTTP_HEADER_BYTES:
            _fail("HTTP_REQUEST_TOO_LARGE")
        stream = None
        try:
            stream = self._connect()
            stream.write_all(request)
            status_code, content_length = self._parse_headers(stream)
            if status_code == 301 or status_code == 302 or 300 <= status_code < 400:
                _fail("HTTP_REDIRECT_UNSUPPORTED")
            if status_code != 200:
                _fail("HTTP_STATUS_NOT_OK")
            if content_length > maximum:
                _fail("HTTP_BODY_TOO_LARGE")
            body = bytearray()
            remaining = content_length
            while remaining:
                size = min(MAX_HTTP_READ_CHUNK, remaining)
                body.extend(stream.read_exact(size))
                remaining -= size
            return bytes(body)
        except NetworkRuntimeError:
            raise
        except Exception as error:
            raise NetworkRuntimeError("HTTP_RESPONSE_INVALID") from error
        finally:
            if stream is not None:
                stream.close()


class Runtime:
    """Generic ED1 V2 runtime; no device-specific node is embedded."""

    tls_verified = True

    def __init__(
        self,
        config,
        *,
        network_module=None,
        socket_module=None,
        ssl_module=None,
        time_module=None,
        ntptime_module=None,
        mqtt_client_class=None,
        mqtt_context_factory=None,
        download_context_factory=None,
        credential_store=None,
    ):
        self.config = config
        self.credential_store = credential_store
        if credential_store is None and getattr(config, "CREDENTIAL_MIGRATION_ENABLED", False) is True:
            import binascii
            import hashlib
            import machine
            from credential_store import CredentialStore

            uid = binascii.hexlify(machine.unique_id()).decode()
            hardware = binascii.hexlify(hashlib.sha256(uid.encode()).digest()).decode()
            self.credential_store = CredentialStore(
                config, getattr(config, "APP_ROOT", "/ed1").rstrip("/") + "/state/identity", hardware
            )
        self.network = (
            network_module
            if network_module is not None
            else self._import_module("network", "WIFI_ADAPTER_UNAVAILABLE")
        )
        self.socket_module = socket_module
        self.ssl_module = ssl_module
        self.clock = (
            time_module
            if time_module is not None
            else self._import_module("time", "CLOCK_ADAPTER_UNAVAILABLE")
        )
        self.ntptime_module = ntptime_module
        self.mqtt_client_class = mqtt_client_class if mqtt_client_class is not None else _V1Client
        self.mqtt_context_factory = mqtt_context_factory
        self.download_context_factory = download_context_factory
        self._validate_static_config()
        self.network_mode = getattr(config, "NETWORK_MODE", "WIFI")
        if self.network_mode not in ("WIFI", "LTE"):
            _fail("NETWORK_MODE_UNSUPPORTED")
        self.network_settings = None
        if getattr(config, "HARDWARE", None) == "ED1-V2":
            from network_settings import NetworkSettings
            root = getattr(config, "APP_ROOT", "/ed1")
            if type(root) is not str or not root.startswith("/") or ".." in root.split("/"):
                _fail("NETWORK_STORE_PATH_INVALID")
            self.network_settings = NetworkSettings(root.rstrip("/") + "/state/network", {"mode": self.network_mode, "ssid": getattr(config, "WIFI_SSID", ""), "password": getattr(config, "WIFI_PASSWORD", "")})
            saved = self.network_settings.profile()
            self.network_mode = saved["mode"]
            config.NETWORK_MODE, config.WIFI_SSID, config.WIFI_PASSWORD = saved["mode"], saved["ssid"], saved["password"]
            self._validate_static_config()
        self.lte = None
        self.wifi_phase = "OFF"
        self.wifi_deadline_ms = None
        self._lte_disabled = False
        self.lte_failures = 0
        self.lte_phase = "OFF"
        self.lte_due_ms = None
        self.lte_deadline_ms = 0
        try:
            self.wlan = self.network.WLAN(self.network.STA_IF)
            if self.network_mode == "LTE":
                self.lte = self.network.LTE()
                if not callable(getattr(self.lte, "connect_unb", None)):
                    _fail("LTE_NONBLOCKING_ADAPTER_UNAVAILABLE")
        except NetworkRuntimeError:
            raise
        except Exception as error:
            raise NetworkRuntimeError("NETWORK_ADAPTER_UNAVAILABLE") from error
        self.last_sync_ms = None
        self.ca_file = getattr(self.config, "CA_FILE", DEFAULT_CA_FILE)
        self.download_transport = FixedHTTPSDownloadTransport(
            self,
            socket_module=socket_module,
            ssl_module=ssl_module,
            clock=self.clock,
            context_factory=download_context_factory,
        )

    @staticmethod
    def _import_module(name, reason):
        try:
            module = __import__(name)
        except ImportError as error:  # pragma: no cover - board dependent
            raise NetworkRuntimeError(reason) from error
        return module

    def _validate_static_config(self):
        config = self.config
        if getattr(config, "UPLOAD_ENABLED", None) is not True:
            # The disabled path is intentionally inert: placeholder/private
            # values must not be inspected or used until commissioning opts in.
            return
        _safe_node(getattr(config, "NODE_ID", None))
        if (
            getattr(config, "MQTT_HOST", None) != MQTT_HOST
            or getattr(config, "MQTT_PORT", None) != MQTT_PORT
        ):
            _fail("UNEXPECTED_MQTT_ENDPOINT")
        if getattr(config, "RELEASE_ORIGIN", None) != HTTPS_ORIGIN:
            _fail("UNEXPECTED_HTTPS_ORIGIN")
        ca_file = getattr(config, "CA_FILE", None)
        _safe_ascii(ca_file, "INVALID_CA_FILE", 128, _is_path_component)
        mode = getattr(config, "NETWORK_MODE", "WIFI")
        if mode not in ("WIFI", "LTE"):
            _fail("NETWORK_MODE_UNSUPPORTED")
        if mode == "LTE":
            apn = getattr(config, "LTE_APN", "")
            if apn:
                _safe_ascii(apn, "INVALID_LTE_APN", 100)
        private_fields = [("MQTT_CLIENT_ID", 128),
            ("MQTT_USERNAME", 256),
            ("MQTT_PASSWORD", 512)]
        if mode == "WIFI":
            private_fields += [("WIFI_SSID", 128), ("WIFI_PASSWORD", 256)]
        for name, maximum in private_fields:
            value = getattr(config, name, None)
            _safe_config_text(value, "INVALID_" + name, maximum)
            if value.startswith("填写") or value.startswith("replace-"):
                _fail("PRIVATE_CONFIG_PLACEHOLDER")
        firmware = _safe_config_text(
            getattr(config, "VENDOR_FIRMWARE", None), "INVALID_VENDOR_FIRMWARE", 32
        )
        if firmware.startswith("填写") or firmware.startswith("replace-"):
            _fail("PRIVATE_CONFIG_PLACEHOLDER")

    @property
    def node_id(self):
        return _safe_node(self.config.NODE_ID)

    def _require_upload_enabled(self):
        if getattr(self.config, "UPLOAD_ENABLED", None) is not True:
            _fail("UPLOAD_DISABLED")
        self._validate_static_config()
        self.ca_file = self.config.CA_FILE

    @property
    def network_connected(self):
        """Report current Wi-Fi reachability independently from clock trust."""
        try:
            if self.network_mode == "LTE":
                # This firmware can report False while authenticated sockets work.
                # This is permission to try a verified transport, not proof of online status.
                return self.lte_phase == "READY"
            return self.wlan.isconnected() is True
        except Exception:
            return False

    def switch_profile(self, profile):
        if self.lte is not None:
            self.lte.active(False)
        self.wlan.active(False)
        self.config.NETWORK_MODE = profile["mode"]
        self.config.WIFI_SSID, self.config.WIFI_PASSWORD = profile["ssid"], profile["password"]
        self._validate_static_config()
        self.network_mode = profile["mode"]
        self.wifi_phase, self.wifi_deadline_ms = "OFF", None
        self._lte_disabled = self.lte is not None
        self.lte_phase, self.lte_due_ms = "OFF", None
        if self.network_mode == "LTE" and self.lte is None:
            self.lte = self.network.LTE()
            if not callable(getattr(self.lte, "connect_unb", None)):
                _fail("LTE_NONBLOCKING_ADAPTER_UNAVAILABLE")

    def transport_success(self):
        self.lte_failures = 0

    def transport_failure(self, error):
        # Certificate/authentication/business rejections must not reset the modem.
        code = error.args[0] if getattr(error, "args", None) else None
        if self.network_mode != "LTE" or code not in (101, 104, 110, 113, 116):
            return
        self.lte_failures += 1
        if self.lte_failures >= 3:
            self.lte_phase = "OFF"
            self.lte_due_ms = self._lte_deadline(_ticks_ms(self.clock), 60000)
            self.lte_failures = 0
            try:  # noqa: SIM105 - MicroPython has no required contextlib dependency.
                self.lte.active(False)
            except Exception:
                pass

    def _lte_deadline(self, now, delay):
        add = getattr(self.clock, "ticks_add", None)
        return add(now, delay) if callable(add) else now + delay

    def _prepare_lte(self):
        now = _ticks_ms(self.clock)
        if (self.lte_phase in ("OFF", "STARTING") and self.lte_due_ms is not None
                and _ticks_diff(self.clock, now, self.lte_due_ms) < 0):
            return
        try:
            if self.lte_phase == "OFF":
                self.wlan.active(False)
                # Disable AP too; do not instantiate or configure a LAN interface.
                if hasattr(self.network, "AP_IF"):
                    self.network.WLAN(self.network.AP_IF).active(False)
                if self.wlan.isconnected():
                    _fail("WIFI_NOT_DISABLED")
                apn = getattr(self.config, "LTE_APN", "")
                self.lte.active(True)
                if apn:
                    self.lte.apn(apn)
                self.lte_phase = "STARTING"
                self.lte_due_ms = self._lte_deadline(now, 1000)
                return
            if self.lte_phase == "STARTING":
                self.lte.connect_unb()
                self.lte_phase = "CONNECTING"
                self.lte_deadline_ms = self._lte_deadline(now, 60000)
            ready = self.lte.isconnected() is True or self.lte.status() == 6
            if ready:
                self.lte_phase = "READY"
                return
            if self.lte_phase == "READY":
                # Try again on the next bounded preparation tick, without resetting the modem.
                self.lte_phase = "CONNECTING"
                self.lte_deadline_ms = self._lte_deadline(now, 60000)
                self.lte.connect_unb()
            if _ticks_diff(self.clock, now, self.lte_deadline_ms) >= 0:
                raise OSError("LTE deadline")
        except Exception:
            self.lte_phase = "OFF"
            self.lte_due_ms = self._lte_deadline(now, 60000)
            try:  # noqa: SIM105 - MicroPython has no required contextlib dependency.
                self.lte.active(False)
            except Exception:
                pass

    def _require_network_connected(self):
        if self.network_connected is not True:
            _fail("WIFI_NOT_CONNECTED")

    def _clock_year_valid(self):
        try:
            value = self.clock.gmtime()
            year = value[0]
        except Exception:
            return False
        return type(year) is int and MIN_VALID_YEAR <= year <= MAX_VALID_YEAR

    def _ntptime(self):
        if self.ntptime_module is not None:
            return self.ntptime_module
        try:
            import ntptime
        except ImportError:
            return None
        return ntptime

    def prepare(self):
        """Connect Wi-Fi and trust UTC only after bounded hourly NTP sync."""

        self._require_upload_enabled()
        try:
            if self.network_mode == "LTE":
                self._prepare_lte()
            else:
                self._prepare_wifi()
        except Exception:
            pass
        return self._prepare_clock()

    def _prepare_wifi_cooperative(self):
        now = _ticks_ms(self.clock)
        try:
            if not self._lte_disabled:
                if self.lte is None:
                    self.lte = self.network.LTE()
                self.lte.active(False)
                self._lte_disabled = True
            if self.wlan.isconnected():
                self.wifi_phase = "READY"
                return
            if self.wifi_phase == "OFF":
                self.wlan.active(True)
                self.wlan.connect(self.config.WIFI_SSID, self.config.WIFI_PASSWORD)
                self.wifi_phase = "CONNECTING"
                self.wifi_deadline_ms = self._lte_deadline(now, WIFI_TIMEOUT_MS)
            elif self.wifi_phase == "READY" or _ticks_diff(self.clock, now, self.wifi_deadline_ms) >= 0:
                _quiet_call(getattr(self.wlan, "disconnect", None))
                self.wifi_phase = "OFF"
        except Exception:
            self.wifi_phase = "OFF"

    def _prepare_wifi(self):
        if self.network_settings is not None:
            self._prepare_wifi_cooperative()
            return
        try:
            self.wlan.active(True)
            if not self.network_connected:
                _quiet_call(getattr(self.wlan, "disconnect", None))
                self.wlan.connect(self.config.WIFI_SSID, self.config.WIFI_PASSWORD)
                started = _ticks_ms(self.clock)
                while not self.network_connected:
                    if _ticks_diff(self.clock, _ticks_ms(self.clock), started) >= WIFI_TIMEOUT_MS:
                        _quiet_call(getattr(self.wlan, "disconnect", None))
                        break
                    sleep = getattr(self.clock, "sleep_ms", None)
                    if not callable(sleep):
                        _quiet_call(getattr(self.wlan, "disconnect", None))
                        break
                    sleep(200)
        except Exception:
            _quiet_call(getattr(self.wlan, "disconnect", None))
            # A valid prior NTP synchronization remains usable for offline
            # timestamping even when the reconnect attempt itself fails.

    def _prepare_clock(self):
        trusted = (
            self.last_sync_ms is not None
            and 0
            <= _ticks_diff(self.clock, _ticks_ms(self.clock), self.last_sync_ms)
            < CLOCK_SYNC_INTERVAL_MS
            and self._clock_year_valid()
        )
        if self.network_connected and not trusted:
            ntptime = self._ntptime()
            if ntptime is None:
                return False
            try:
                ntptime.timeout = NTP_TIMEOUT_SECONDS
            except Exception:
                return False
            network_error = None
            for host in NTP_HOSTS:
                try:
                    ntptime.host = host
                    ntptime.settime()
                    if not self._clock_year_valid():
                        raise OSError("clock out of range")
                    self.last_sync_ms = _ticks_ms(self.clock)
                    trusted = True
                    self.transport_success()
                    break
                except Exception as error:
                    code = error.args[0] if getattr(error, "args", None) else None
                    if code in (101, 104, 110, 113, 116):
                        network_error = error
            if not trusted and network_error is not None:
                self.transport_failure(network_error)
        return trusted

    def _mqtt_context(self):
        if self.mqtt_context_factory is not None:
            return self.mqtt_context_factory()
        # The V1 VerifiedContext is the board-validated MQTT TLS adapter.  A
        # caller may inject a factory when testing or when the CA filename is
        # deliberately different from the V1 bundle's fixed public CA.
        try:
            from wifi_runtime import VerifiedContext as v1_context
        except ImportError:
            v1_context = None
        if v1_context is not None and self.ca_file == DEFAULT_CA_FILE and self.ssl_module is None:
            return v1_context()
        return VerifiedContext(ssl_module=self.ssl_module, ca_file=self.ca_file, clock=self.clock)

    def mqtt_factory(self):
        self._require_upload_enabled()
        self._require_network_connected()
        client_class = self.mqtt_client_class
        if client_class is None:
            try:
                from wifi_runtime import Client as client_class
            except ImportError:
                _fail("MQTT_ADAPTER_UNAVAILABLE")
        config = self.config
        identity = self.credential_store.profile() if self.credential_store is not None else {
            "client_id": config.MQTT_CLIENT_ID, "username": config.MQTT_USERNAME,
            "password": config.MQTT_PASSWORD,
        }
        try:
            return client_class(
                identity["client_id"].encode(),
                config.MQTT_HOST,
                port=config.MQTT_PORT,
                user=identity["username"].encode(),
                password=identity["password"].encode(),
                keepalive=60,
                ssl=self._mqtt_context(),
            )
        except NetworkRuntimeError:
            raise
        except Exception as error:
            raise NetworkRuntimeError("MQTT_ADAPTER_UNAVAILABLE") from error


__all__ = [
    "DEFAULT_CA_FILE",
    "FixedHTTPSDownloadTransport",
    "HTTPS_HOST",
    "HTTPS_ORIGIN",
    "HTTPS_PORT",
    "MAX_CONFIG_BYTES",
    "MAX_PACKAGE_FILE_BYTES",
    "MAX_PACKAGE_MANIFEST_BYTES",
    "MQTT_HOST",
    "MQTT_PORT",
    "NetworkRuntimeError",
    "Runtime",
    "VerifiedContext",
    "validate_download_path",
]
