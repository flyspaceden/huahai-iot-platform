"""多路 485 管理：对外和单路的 SerialScheduler 一样，里面每一路各有一个。

两路轮流读，不同时读。两路上可以有相同地址的探头。
"""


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
        _error("UART_CONFIGURATION_FAILED")


class SerialGroup:
    def __init__(self, clock, ports, scheduler_class, bus_settings, derive_timing, first_bus):
        self._clock = clock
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
        try:
            for index, item in enumerate(settings):
                touched = index + 1
                _init_uart(self._uarts[index], item)
        except MultiBusError as error:
            # 出错的那一路可能已改了一半，也要改回去；一路改不回去不影响另一路。
            for index in range(min(touched, len(self._settings))):
                try:  # noqa: SIM105 - MicroPython 没有 contextlib
                    _init_uart(self._uarts[index], self._settings[index])
                except MultiBusError:
                    pass
            raise error
        self._settings = settings
        self._schedulers = candidates
        self._turn = 0
        return True

    def _scheduler(self, bus_id):
        for child in self._schedulers:
            if child.bus_id == bus_id:
                return child
        _error("UNKNOWN_BUS")

    def step(self, now_ms=None):
        """只读一路；先记好下一次轮到谁，这一路出错也不耽误另一路。"""
        if not self._schedulers:
            _error("SERIAL_GROUP_NOT_CONFIGURED")
        child = self._schedulers[self._turn]
        self._turn = (self._turn + 1) % len(self._schedulers)
        return child.step(now_ms)

    def diagnostic_read(self, bus_id, address, function, start, count):
        return self._scheduler(bus_id).diagnostic_read(bus_id, address, function, start, count)

    def address_change(self, bus_id, profile_id, old_address, new_address):
        return self._scheduler(bus_id).address_change(bus_id, profile_id, old_address, new_address)

    @property
    def devices(self):
        return [device for child in self._schedulers for device in child.devices]

    def state(self, asset_id=None):
        merged = {}
        for child in self._schedulers:
            merged.update(child.state())
        if asset_id is None:
            return merged
        if asset_id not in merged:
            _error("UNKNOWN_DEVICE_ASSET")
        return merged[asset_id]
