"""多路 485 管理：对外和单路的 SerialScheduler 一样，里面每一路各有一个。

两路轮流读，不同时读。两路上可以有相同地址的探头。
一路串口打不开时，另一路照常读；坏的那路隔一会儿再开，它的探头报读取失败。
给了 runtime 时，每次 step 读完探头顺带让联网切换、相机各干一小步；它们出任何错都只记在
net_error、camera_error，不往外抛。
"""

REOPEN_INTERVAL_MS = 30000
CAMERA_SETTINGS = "/camera_settings.json"  # 没有这个文件 = 没装相机，连相机模块都不导入
_PORT_FAILED = "UART_CONFIGURATION_FAILED"


class MultiBusError(ValueError):
    def __init__(self, reason_code):
        self.reason_code = reason_code


def _error(reason):
    raise MultiBusError(reason)


def _init_uart(uart, settings):
    parity = {"N": None, "E": 0, "O": 1}[settings["parity"]]
    try:
        uart.init(baudrate=settings["baudrate"], bits=settings["data_bits"], parity=parity,
                  stop=settings["stop_bits"], timeout=0)
    except Exception:
        _error(_PORT_FAILED)


class SerialGroup:
    def __init__(self, clock, ports, scheduler_class, bus_settings, derive_timing, first_bus, runtime=None):
        self._clock = clock
        self._runtime = runtime
        self._camera_tried = runtime is None  # 没给 runtime 就不找相机
        self.camera = None  # CameraWorker；没有设置文件、没装相机模块或建不起来时是 None
        self.camera_error = None
        self.app = None  # Application；主程序建好后填进来
        self._net_tried = False
        self.net = None  # net_switch.Switch；接不上时是 None，联网照旧由 runtime 管
        self.net_error = None
        self._names = [name for name, _uart in ports]
        self._uarts = [uart for _name, uart in ports]
        self._scheduler_class = scheduler_class
        self._bus_settings = bus_settings
        self._derive_timing = derive_timing
        # 只取串口参数；总线名以板型表为准。
        first = dict(first_bus)
        first["bus_id"] = self._names[0]
        self._default_buses = [first] + [{"bus_id": name} for name in self._names[1:]]
        self._settings = []
        self._schedulers = []
        self._dead = {}  # 打不开的那一路的序号 → 下次再开的时刻
        self._turn = 0

    def _ordered_settings(self, buses):
        if type(buses) is not list or len(buses) != len(self._names):
            _error("BUS_LIST_UNSUPPORTED")
        by_name = {}
        for bus in buses:
            settings = self._bus_settings(bus, "SNAPSHOT_BUS")
            by_name[settings["bus_id"]] = settings
        if set(by_name) != set(self._names):
            _error("BUS_LIST_UNSUPPORTED")
        return [by_name[name] for name in self._names]

    def _build(self, index, settings, devices, revision, epoch):
        timeout_ms, delay_ms = self._derive_timing(devices, settings)
        kept = {}
        if self._schedulers:
            old = self._schedulers[index]
            for name in ("retry_backoff_ms", "max_backoff_ms", "poll_ms", "request_builder",
                         "response_decoder"):
                kept[name] = getattr(old, name)
        return self._scheduler_class(
            self._uarts[index], self._clock, devices, bus_id=settings["bus_id"],
            config_revision=revision, config_epoch=epoch, timeout_ms=timeout_ms,
            inter_frame_delay_ms=delay_ms, **kept
        )

    def configure(self, body, epoch):
        """换成新配置；任何一步失败都保持原样并把错误往上抛。"""
        if body is None:
            body = {"buses": self._default_buses, "devices": [], "revision": 1}
        settings = self._ordered_settings(body["buses"])
        devices = {name: [] for name in self._names}
        for device in body["devices"]:
            if device["bus_id"] not in devices:
                _error("UNKNOWN_BUS")
            devices[device["bus_id"]].append(device)
        candidates = [
            self._build(index, item, devices[item["bus_id"]], body["revision"], epoch)
            for index, item in enumerate(settings)
        ]
        touched = 0
        failed = []
        try:
            for index, item in enumerate(settings):
                touched = index + 1
                try:
                    _init_uart(self._uarts[index], item)
                except MultiBusError:
                    # 开机时打不开、或本来就坏着的一路，不拦住好的那一路。
                    if self._settings and index not in self._dead:
                        raise
                    failed.append(index)
            if len(failed) == len(settings):
                _error(_PORT_FAILED)
        except MultiBusError as error:
            # 出错的那一路可能已改了一半，也要改回去；一路改不回去不影响另一路。
            for index in range(min(touched, len(self._settings))):
                try:
                    _init_uart(self._uarts[index], self._settings[index])
                except MultiBusError:
                    self._mark_dead(index)
            raise error
        self._settings = settings
        self._schedulers = candidates
        self._dead = {}
        for index in failed:
            self._mark_dead(index)
        self._turn = 0
        return True

    def _mark_dead(self, index):
        self._dead[index] = self._schedulers[index]._later(self._clock.ticks_ms(), REOPEN_INTERVAL_MS)

    def _reopen(self, index):
        try:
            _init_uart(self._uarts[index], self._settings[index])
        except MultiBusError:
            self._mark_dead(index)
            return False
        del self._dead[index]
        child = self._schedulers[index]
        for device in child.devices:
            child.reset_device(device["asset_id"])  # 坏着的时候没轮到过，马上读
        return True

    def _scheduler(self, bus_id):
        for index, child in enumerate(self._schedulers):
            if child.bus_id == bus_id:
                if index in self._dead and not self._reopen(index):
                    _error(_PORT_FAILED)
                return child
        _error("UNKNOWN_BUS")

    def step(self, now_ms=None):
        """只读一路；先记好下一次轮到谁，这一路出错也不耽误另一路。"""
        if not self._schedulers:
            _error("SERIAL_GROUP_NOT_CONFIGURED")
        index = self._turn
        self._turn = (index + 1) % len(self._schedulers)
        try:
            if index in self._dead and (
                self._clock.ticks_diff(self._clock.ticks_ms(), self._dead[index]) < 0
                or not self._reopen(index)
            ):
                events = []
            else:
                events = self._schedulers[index].step(now_ms)
        finally:
            self._net_step(now_ms)  # 读探头出错也照样管联网
        self._camera_step(now_ms)
        return events

    def _net_step(self, now_ms):
        """联网切换走一小步。第一次才接；接不上就不再试。任何错都不往外抛。"""
        try:
            if self.app is not None and not self._net_tried:
                self._net_tried = True
                import net_switch

                self.net = net_switch.attach(self._runtime, self.app)
                self.app.capabilities["network_switch_v1"] = True
            if self.net is not None:
                self.net.step(now_ms)
        except Exception as error:
            # 不用 str(error)：不能把 WiFi 密码带进状态
            self.net_error = type(error).__name__

    def roll_back(self):
        """退回上一版程序并重启。退不了回 False，状态不动。

        不用 AppSlots.rollback()：它让旧程序再走一遍试运行，最后变成 HEALTHY，看不出新版失败过，
        平台会一直重发同一版。状态是 ROLLED_BACK 时，旧程序会告诉平台这一版退回了，不再下载。
        """
        try:
            slots, reboot = self.app.app_slots, self.app.reboot_callback
            state = slots.state()
            if not callable(reboot):
                return False
            if state["pending_slot"] is not None:
                if state["active_slot"] is None:
                    return False  # 这是第一版，退了就没有程序了
                slots.revert()
            elif state["status"] == "HEALTHY" and state["previous_slot"] is not None:
                old = [state["previous_" + name] for name in ("slot", "version", "package_sha256")]
                slots._require_slot_verified(old[0], old[1], old[2], "PREVIOUS_SLOT_MISSING")
                state["active_slot"], state["active_version"], state["active_package_sha256"] = old
                for name in ("slot", "version", "package_sha256"):
                    state["previous_" + name] = state["pending_" + name] = None
                state["trial_attempts"] = 0
                state["status"] = "ROLLED_BACK"
                state["generation"] += 1
                slots._write_state(state)
            else:
                return False
        except Exception as error:
            self.net_error = getattr(error, "reason_code", None) or type(error).__name__
            return False
        try:
            reboot()
        except Exception:
            self.app.last_error = "REBOOT_FAILED"  # 已经退好了，下次开机就是旧程序
        return True

    def _camera_step(self, now_ms):
        """相机干一小步。第一次才建；建不起来就不再试。任何错都不往外抛。"""
        try:
            if not self._camera_tried:
                self._camera_tried = True
                import os

                try:
                    os.stat(CAMERA_SETTINGS)
                except OSError:
                    return  # 不导入 camera_worker：省下编译几千行和常驻的几百 KB
                import camera_worker

                self.camera = camera_worker.attach(self._runtime)
            if self.camera is not None:
                self.camera.step(now_ms)
        except Exception as error:
            # 不用 str(error)：不能把相机密码带进状态
            code = getattr(error, "reason_code", None)
            self.camera_error = code if type(code) is str else type(error).__name__

    def camera_ptz(self, request, report):
        """调球机指令转给相机模块；没装相机回 UNKNOWN_CAMERA。回 None 表示已排队。"""
        if self.camera is None:
            return "UNKNOWN_CAMERA"
        return self.camera.ptz_submit(request, report)

    def diagnostic_read(self, bus_id, address, function, start, count):
        return self._scheduler(bus_id).diagnostic_read(bus_id, address, function, start, count)

    def address_change(self, bus_id, profile_id, old_address, new_address):
        return self._scheduler(bus_id).address_change(bus_id, profile_id, old_address, new_address)

    @property
    def devices(self):
        return [device for child in self._schedulers for device in child.devices]

    def state(self, asset_id=None):
        merged = {}
        for index, child in enumerate(self._schedulers):
            states = child.state()
            if index in self._dead:
                for item in states.values():
                    item["healthy"] = False
                    item["last_error"] = _PORT_FAILED
            merged.update(states)
        if asset_id is None:
            return merged
        if asset_id not in merged:
            _error("UNKNOWN_DEVICE_ASSET")
        return merged[asset_id]
