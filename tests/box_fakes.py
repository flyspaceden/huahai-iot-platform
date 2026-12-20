"""整台盒子的假环境：时钟、串口、网络和平台，用来跑真的盒子程序。"""

import hashlib
import importlib
import json
import sys
import time
import types

from test_ed2_application import KEY, NODE, Machine, load

from huahai_iot.config_dispatch import build_config_manifest
from huahai_iot.sensor_configuration import CapabilityProfile, GatewayConfiguration, compile_configuration

application = load("application")
network_runtime = load("network_runtime")
ConfigStore = load("config_store").ConfigStore

PERIOD = 1 << 30
HALF = PERIOD >> 1
MINUTE = 60 * 1000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
EPOCH = 1800000000
KEEPALIVE_MS = 90 * 1000  # 60 秒的 1.5 倍，超过后 MQTT 服务端断开
MODELS = {
    "ED1": ("ED1-V2", "LTE", ("rs485-1",)),
    "ED2": ("ED2-V1", "WIFI", ("rs485-1", "rs485-2")),
}


class BoxClock:
    """和 MicroPython 一样：ticks 到 2^30 回到 0，算术只认合法的 ticks。"""

    def __init__(self, start=0):
        self.start = start
        self.total = 0

    @staticmethod
    def _tick(value):
        # 真机上超出小整数范围的值会被当成指针，结果是乱的。
        assert type(value) is int and 0 <= value < PERIOD, f"不是合法的 ticks：{value}"
        return value

    def ticks_ms(self):
        return (self.start + self.total) % PERIOD

    def ticks_add(self, tick, delta):
        if not -HALF < delta < HALF:
            raise OverflowError
        return (self._tick(tick) + delta) % PERIOD

    def ticks_diff(self, end, start):
        return (self._tick(end) - self._tick(start) + HALF) % PERIOD - HALF

    def sleep_ms(self, amount):
        self.total += amount

    def time(self):
        return EPOCH + self.total // 1000

    def gmtime(self, seconds=None):
        return tuple(time.gmtime(self.time() if seconds is None else seconds))


class Server:
    """平台和网络：记下每条读数，按平台的规则限速、去重、回执。"""

    def __init__(self, clock, quota=None):
        self.clock = clock
        self.quota = quota
        self.online = True
        self.ntp = True
        self.stored = {}
        self.arrivals = []
        self.hellos = []
        self.acks = []
        self.reports = []
        self.outbound = []
        self.silence = 0
        self.ntp_calls = []
        self._accepted = []
        self.receipt_delay = 0

    def client(self, *_args, **_kwargs):
        return Client(self)

    def telemetry(self, body):
        now = self.clock.total
        self._accepted = [at for at in self._accepted if at > now - MINUTE]
        if self.quota is not None and len(self._accepted) >= self.quota:
            self.receipt(status="RETRY", scope="NODE", node_id=NODE, reason_code="RATE_LIMIT",
                         retry_after_seconds=(self._accepted[0] + MINUTE - now) // 1000 + 1,
                         retry_until=EPOCH)
            return
        self._accepted.append(now)
        self.arrivals.append((now, body["message_id"]))
        previous = self.stored.setdefault(body["message_id"], body["payload"])
        assert previous == body["payload"], "同一个编号用在了两条读数上"
        self.receipt(message_id=body["message_id"], status="STORED", trace_id="trace-1")

    def receipt(self, **body):
        self.send(f"huahai/v1/devices/{NODE}/receipts", json.dumps(body).encode(), self.receipt_delay)

    def send(self, topic, raw, delay=0):
        self.outbound.append((self.clock.total + delay, topic.encode(), raw))

    def deliver(self, callback):
        if self.outbound and self.outbound[0][0] <= self.clock.total:
            callback(*self.outbound.pop(0)[1:])
            return True
        return False


class Client:
    def __init__(self, server):
        self.server = server

    def _alive(self):
        server = self.server
        if not server.online:
            server.clock.sleep_ms(10000)
            raise OSError(110)
        server.silence = max(server.silence, server.clock.total - self.last)
        self.last = server.clock.total

    def set_callback(self, callback):
        self.callback = callback

    def connect(self):
        self.last = self.server.clock.total
        self._alive()

    def subscribe(self, _topic, qos):
        self._alive()

    def check_msg(self):
        if self.server.online:
            self.server.deliver(self.callback)

    def publish(self, topic, raw, *, retain, qos):
        self._alive()
        while self.server.deliver(self.callback):  # 等确认时顺带收到的消息
            pass
        body = json.loads(raw)
        server = self.server
        {"telemetry": server.telemetry, "hello": server.hellos.append, "ack": server.acks.append,
         "reported": server.reports.append}[topic.decode().rsplit("/", 1)[1]](body)

    def disconnect(self):
        pass


class Wlan:
    """一块无线网卡；4G 盒子的 WiFi 一直不通（unused）。"""

    def __init__(self, server, unused=False):
        self.server = server
        self.unused = unused

    def active(self, _value=None):
        return True

    def isconnected(self):
        return self.server.online and not self.unused

    def connect(self, *_args):
        pass

    def connect_unb(self):
        pass

    def disconnect(self):
        pass

    def status(self):
        return 0


class Ntp:
    def __init__(self, server):
        self.server = server

    def settime(self):
        self.server.ntp_calls.append(self.server.clock.total)
        if not (self.server.online and self.server.ntp):
            self.server.clock.sleep_ms(5000)
            raise OSError(110)


def snapshot(model, revision=1, interval=30, channels=5, devices=None):
    buses = MODELS[model][2]
    count = len(buses) if devices is None else devices

    def device(number):
        return {
            "asset_id": f"asset-{number}", "point_id": "plot-1", "bus_id": buses[number % len(buses)],
            "modbus_address": number + 1, "interval_seconds": interval,
            "template": {
                "template_id": "soil", "version": 1, "source_ref": "fixture",
                "blocks": [{"block_id": "soil", "function": 3, "start": 0, "count": channels}],
                "outputs": [{
                    "channel_key": f"value-{index}", "metric_code": 41301, "unit": "℃", "block_id": "soil",
                    "register_offset": index, "data_type": "u16", "byte_order": "AB", "scale": 0.1,
                } for index in range(channels)],
            },
            "channels": [{"channel_id": f"channel-{number}-{index}", "channel_key": f"value-{index}"}
                         for index in range(channels)],
        }

    body = GatewayConfiguration.model_validate({
        "node_id": NODE, "buses": [{"bus_id": name, "baudrate": 9600} for name in buses],
        "devices": [device(number) for number in range(count)],
    })
    return compile_configuration(body, revision, CapabilityProfile()).payload


class Box:
    """一台正在运行的盒子；start 之后每次 step 是主循环的一圈。"""

    def __init__(self, root, monkeypatch, model, start=0, quota=None):
        self.root, self.model = root, model
        self.hardware, self.mode, _buses = MODELS[model]
        self.clock = BoxClock(start)
        self.server = Server(self.clock, quota)
        self.machine = Machine()
        self.resets = []
        monkeypatch.setitem(sys.modules, "machine", self.machine)
        monkeypatch.setattr("os.uname", lambda: types.SimpleNamespace(machine="HaaS506-ED2 module"))
        monkeypatch.setattr("os.sync", lambda: None)
        monkeypatch.setattr("os.fsync", lambda _fd: None)
        monkeypatch.setattr(time, "ticks_us", lambda: 0, raising=False)
        monkeypatch.setattr(time, "ticks_diff", lambda current, start: current - start, raising=False)
        monkeypatch.setattr(time, "sleep_us", lambda _amount: None, raising=False)
        for name in ("multi_bus", "board_ed2", "segment_outbox"):
            monkeypatch.delitem(sys.modules, name, raising=False)
        # 相机设置文件指到这台假盒子自己的目录（不存在 = 没装相机）：跑测试的电脑根目录有
        # /camera_settings.json 也不会让整盒测试去建相机
        multi_bus = importlib.import_module("multi_bus")
        monkeypatch.setattr(multi_bus, "CAMERA_SETTINGS", str(root / "camera_settings.json"))

    def configure(self, payload, seq=1):
        (self.root / "state").mkdir(exist_ok=True)
        ConfigStore(str(self.root / "state/config")).commit(payload, 1, seq)

    def boot(self):
        wlan, modem = Wlan(self.server, unused=self.mode == "LTE"), Wlan(self.server)
        config = types.SimpleNamespace(
            NODE_ID=NODE, APP_ROOT=str(self.root), CONTROL_KEY_HEX=KEY.hex(), CONTROL_EPOCH=1,
            UPLOAD_ENABLED=True, HARDWARE=self.hardware, VENDOR_FIRMWARE="0.1.1",
            CONFIG_SCHEMA="HH-CONFIG-v1", LAUNCHER_VERSION="1.0.0",
            CONFIG_STATE_DIR=str(self.root / "state/config"),
            TELEMETRY_QUEUE_PATH=str(self.root / "state/telemetry-v2.json"), validate=lambda: True,
            NETWORK_MODE=self.mode, LTE_APN="", WIFI_SSID="test", WIFI_PASSWORD="test-password",
            MQTT_HOST=network_runtime.MQTT_HOST, MQTT_PORT=8883, MQTT_CLIENT_ID="c", MQTT_USERNAME="u",
            MQTT_PASSWORD="p", RELEASE_ORIGIN=network_runtime.HTTPS_ORIGIN, CA_FILE="isrgrootx1.pem",
        )
        runtime = network_runtime.Runtime(
            config, network_module=types.SimpleNamespace(WLAN=lambda _i: wlan, STA_IF=0, LTE=lambda: modem),
            time_module=self.clock, ntptime_module=Ntp(self.server), mqtt_client_class=self.server.client,
            mqtt_context_factory=lambda: None,
        )
        runtime.reboot = lambda: self.resets.append(self.clock.total)
        runtime.download_transport = types.SimpleNamespace(fetch=lambda _path, _grant=None: self.payload)
        result = application.run(runtime=runtime, config=config, root=str(self.root), iterations=1)
        self.runtime, self.app, self.outbox = runtime, result["application"], result["outbox"]
        return self

    def send_configuration(self, payload, revision):
        self.payload = payload
        self.server.send(f"huahai/control/v1/devices/{NODE}/desired", build_config_manifest(
            control_key=KEY, node=NODE, control_epoch=1, nonce=self.app.boot_nonce, seq=revision,
            revision=revision, payload_sha256=hashlib.sha256(payload).hexdigest(),
        ).raw)

    def run_until(self, total, pause=100):
        while self.clock.total < total:
            self.app.step(self.clock.ticks_ms())
            self.clock.sleep_ms(pause)
        return self

