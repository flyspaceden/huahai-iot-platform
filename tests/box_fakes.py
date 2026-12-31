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
net_switch = importlib.import_module("net_switch")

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
        self.code = 0  # status() 报的数
        self.rssi = -60
        self.address = ("192.168.60.20", "255.255.255.0", "192.168.60.1", "192.168.60.1")
        self.nearby = []  # scan() 搜到的
        self.calls = []

    def active(self, value=None):
        self.calls.append(("active", value))
        return True

    def isconnected(self):
        return self.server.online and not self.unused

    def connect(self, *args):
        self.calls.append(("connect", *args))
        if args and len(args[0].encode()) > 32:
            raise ValueError("ssid too long")

    def connect_unb(self):
        pass

    def disconnect(self):
        self.calls.append(("disconnect",))

    def status(self, name=None):
        if name != "rssi":
            return self.code
        if not self.isconnected():
            raise OSError("not connected")
        return self.rssi

    def ifconfig(self):
        return self.address

    def scan(self):
        return self.nearby


class Lte:
    """ED2 的 4G 模块；每次厂家调用记进 calls。没联上时 ifconfig() 回乱的地址，和实物一样。"""

    def __init__(self, server, calls=None):
        self.server = server
        self.calls = [] if calls is None else calls
        self.card = "8986" + "0" * 16
        self.level = 23  # csq
        self.works = True  # 拨号能不能成
        self.up = False
        self.dial_ms = 3000  # connect_unb 卡住多久
        self.address = ("192.168.70.100", "255.255.255.0", "192.168.70.1", "192.168.70.1")

    def active(self, value=None):
        self.calls.append(("active", value))
        if not value:
            self.up = False

    def apn(self, name):
        self.calls.append(("apn", name))

    def iccid(self):
        self.calls.append(("iccid",))
        return self.card

    def csq(self):
        self.calls.append(("csq",))
        return self.level

    def connect_unb(self):
        self.calls.append(("connect_unb",))
        self.server.clock.sleep_ms(self.dial_ms)
        self.up = self.works

    def isconnected(self):
        return self.up

    def status(self):
        return 6 if self.up else 0

    def ifconfig(self):
        return self.address if self.up else ("63.12.200.1", "0.0.0.0", "8.1.0.0", "60.3.7.9")


class Route:
    """network.route：记下默认出口指到了哪块网卡。"""

    def __init__(self):
        self.default = None

    def set_default(self, nic):
        self.default = nic


def pin_class(calls):
    """假的 machine.Pin；每次改电平记进 calls。"""

    class Pin:
        OUT = 1

        def __init__(self, number, _mode=None, value=None):
            self.number = number
            if value is not None:
                self.value(value)

        def value(self, level):
            calls.append(("pin", self.number, level))

    return Pin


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


def offline(_runtime, **_options):
    def connect():
        raise OSError(113)

    return connect


class Box:
    """一台正在运行的盒子；start 之后每次 step 是主循环的一圈。"""

    def __init__(self, root, monkeypatch, model, start=0, quota=None):
        self.root, self.model = root, model
        self.hardware, self.mode, _buses = MODELS[model]
        self.clock = BoxClock(start)
        self.server = Server(self.clock, quota)
        self.machine = Machine()
        self.resets = []
        self.wifi, self.no_wifi = ("test", "test-password"), False  # 装机 WiFi；no_wifi：现场没有 WiFi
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
        # 联网设置文件也一样；别的测试会清模块缓存，这里固定成同一份 net_switch
        monkeypatch.setitem(sys.modules, "net_switch", net_switch)
        monkeypatch.setattr(net_switch, "STATE_PATH", str(root / "network_settings.json"))
        # 盒子会向正式平台报联网状态：整盒测试里一律连不上，要用的测试自己换
        monkeypatch.setattr(importlib.import_module("camera_uplink"), "connector", offline)

    def configure(self, payload, seq=1):
        (self.root / "state").mkdir(exist_ok=True)
        ConfigStore(str(self.root / "state/config")).commit(payload, 1, seq)

    def boot(self):
        wlan = Wlan(self.server, unused=self.mode == "LTE" or self.no_wifi)
        self.modem = modem = Lte(self.server) if self.model == "ED2" else Wlan(self.server)
        config = types.SimpleNamespace(
            NODE_ID=NODE, APP_ROOT=str(self.root), CONTROL_KEY_HEX=KEY.hex(), CONTROL_EPOCH=1,
            UPLOAD_ENABLED=True, HARDWARE=self.hardware, VENDOR_FIRMWARE="0.1.1",
            CONFIG_SCHEMA="HH-CONFIG-v1", LAUNCHER_VERSION="1.0.0",
            CONFIG_STATE_DIR=str(self.root / "state/config"),
            TELEMETRY_QUEUE_PATH=str(self.root / "state/telemetry-v2.json"), validate=lambda: True,
            NETWORK_MODE=self.mode, LTE_APN="", WIFI_SSID=self.wifi[0], WIFI_PASSWORD=self.wifi[1],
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

