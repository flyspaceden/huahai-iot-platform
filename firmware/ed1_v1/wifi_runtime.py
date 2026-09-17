"""ED1 factory SSLContext/WLAN adapter, with bounded MQTT stream operations.

Uses the same TLS API tested on the real V1 box. MQTT/application/file-system
behavior still needs field acceptance. Never prints connection credentials.
"""
import time
from hh_mqtt_base import MQTTClient, MQTTException


class BoundedStream:
    def __init__(self, sock, clock=time, timeout_socket=None):
        self.sock, self.clock = sock, clock
        # MicroPython 1.22 SSLSocket exposes read/write/setblocking, but not
        # settimeout. Its I/O delegates to the retained underlying socket.
        # CPython detaches that raw socket, so prefer the TLS setter if present.
        self.timeout_socket = sock if callable(getattr(sock, 'settimeout', None)) else timeout_socket
        if not callable(getattr(self.timeout_socket, 'settimeout', None)):
            raise ValueError('bounded TLS timeout control unavailable')
        self.nonblocking = False
        self.begin()

    def begin(self):
        self.started = self.clock.ticks_ms()

    def remaining(self):
        remaining = 10000 - self.clock.ticks_diff(self.clock.ticks_ms(), self.started)
        if remaining <= 0:
            raise OSError('MQTT operation timeout')
        return remaining / 1000

    def read(self, size):
        if not 0 <= size <= 4096:
            raise OSError('invalid MQTT read length')
        data = bytearray()
        while len(data) < size:
            self.timeout_socket.settimeout(0 if self.nonblocking and not data else self.remaining())
            try:
                part = self.sock.read(size - len(data))
            except OSError as error:
                if self.nonblocking and not data and error.args and error.args[0] in (11, 35):
                    return None
                raise
            if part is None:
                if self.nonblocking and not data:
                    return None
                self.remaining()
                self.clock.sleep_ms(5)
                continue
            if not part:
                raise OSError('MQTT socket closed')
            data.extend(part)
        return bytes(data)

    def write(self, data, size=None):
        data = memoryview(data)[:size] if size is not None else memoryview(data)
        offset = 0
        while offset < len(data):
            self.timeout_socket.settimeout(self.remaining())
            count = self.sock.write(data[offset:])
            if not count:
                raise OSError('MQTT write incomplete')
            offset += count
        return offset

    def setblocking(self, enabled):
        self.nonblocking = not enabled
        self.timeout_socket.settimeout(self.remaining() if enabled else 0)

    def close(self):
        self.sock.close()


class VerifiedContext:
    def __init__(self):
        import ssl
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.context.verify_mode = ssl.CERT_REQUIRED
        self.context.load_verify_locations(cafile='isrgrootx1.pem')

    def wrap_socket(self, sock, server_hostname):
        wrapped = self.context.wrap_socket(sock, server_hostname=server_hostname)
        try:
            return BoundedStream(wrapped, timeout_socket=sock)
        except Exception:
            wrapped.close()
            raise


class Client(MQTTClient):
    def _call(self, operation, *args, **kwargs):
        if isinstance(self.sock, BoundedStream):
            self.sock.begin()
        try:
            return operation(*args, **kwargs)
        except (MQTTException, AssertionError, ValueError, IndexError) as error:
            raise OSError('MQTT protocol/authentication error') from error

    def connect(self):
        return self._call(super().connect, timeout=10)

    def publish(self, topic, msg, retain=False, qos=1):
        if qos != 1 or retain or len(msg) > 4096:
            raise ValueError('telemetry requires QoS1, retain=False, <=4096 bytes')
        if self.pid >= 65535:
            self.pid = 0
        return self._call(super().publish, topic, msg, retain=False, qos=1)

    def subscribe(self, topic, qos=1):
        if self.pid >= 65535:
            self.pid = 0
        return self._call(super().subscribe, topic, qos=qos)

    def check_msg(self):
        return self._call(super().check_msg)

    def ping(self):
        return self._call(super().ping)

    def disconnect(self):
        try:
            if self.sock is not None:
                self._call(super().disconnect)
        finally:
            if self.sock is not None:
                self.sock.close()
                self.sock = None


class Runtime:
    tls_verified = True  # Required CA+hostname API was verified on this box.

    def __init__(self, config):
        import network
        if config.NODE_ID != 'ed1-yangjiang-01' or config.MQTT_PORT != 8883:
            raise ValueError('incorrect Yangjiang device config')
        if config.MQTT_HOST != 'iot-admin.huahainongke.com':
            raise ValueError('unexpected MQTT host')
        if not config.WIFI_SSID or config.WIFI_SSID.startswith('填写'):
            raise ValueError('fill Wi-Fi settings in device_config.py first')
        self.config = config
        self.wlan = network.WLAN(network.STA_IF)
        self.last_sync = None

    def prepare(self):
        self.wlan.active(True)
        if not self.wlan.isconnected():
            self.wlan.disconnect()
            self.wlan.connect(self.config.WIFI_SSID, self.config.WIFI_PASSWORD)
            start = time.ticks_ms()
            while not self.wlan.isconnected() and time.ticks_diff(time.ticks_ms(), start) < 20000:
                time.sleep_ms(200)
            if not self.wlan.isconnected():
                self.wlan.disconnect()
        trusted = self.last_sync is not None and 0 <= time.ticks_diff(time.ticks_ms(), self.last_sync) < 3600000
        if self.wlan.isconnected() and not trusted:
            import ntptime
            ntptime.timeout = 5
            for host in ('ntp.aliyun.com', 'pool.ntp.org'):
                try:
                    ntptime.host = host
                    ntptime.settime()
                    if not 2026 <= time.gmtime()[0] <= 2035:
                        raise OSError('clock out of range')
                    self.last_sync = time.ticks_ms()
                    trusted = True
                    break
                except OSError:
                    pass
        return trusted

    def mqtt_factory(self):
        c = self.config
        return Client(c.MQTT_CLIENT_ID.encode(), c.MQTT_HOST, port=c.MQTT_PORT,
                      user=c.MQTT_USERNAME.encode(), password=c.MQTT_PASSWORD.encode(),
                      keepalive=60, ssl=VerifiedContext())
