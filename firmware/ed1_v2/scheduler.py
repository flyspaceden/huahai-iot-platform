"""Bounded, single-bus Modbus scheduler for the ED1 V2 application.

The scheduler owns no threads and imports no UART implementation.  A caller
injects one UART-like object (``any/read/write``) and one clock-like object
(``ticks_ms/ticks_diff/sleep_ms``).  Every transaction is serialized, has a
finite read deadline, and records backoff independently per physical sensor.
One timeout therefore cannot stop later healthy devices from being sampled.

Events contain the selected channel identity, binding revision, configuration
revision, decoded value, and the complete response frame as lower-case hex.
The frame is retained as evidence for the server's frozen-template re-decode;
this module never changes a frame into a newly serialized value.
"""

try:
    from template_codec import build_read_request, decode_response, validate_block, validate_output
except ImportError:
    build_read_request = None
    decode_response = None
    validate_block = None
    validate_output = None


MAX_DEVICES = 16
MAX_CHANNELS = 64
MAX_COUNTER = (1 << 63) - 1
MAX_FRAME_BYTES = 255


class SchedulerError(ValueError):
    """Bounded scheduler or injected-transport failure."""

    def __init__(self, reason_code):
        self.reason_code = reason_code
        # Exception.__new__ stores args; MicroPython has no ValueError.__init__.


SerialSchedulerError = SchedulerError


def _error(reason):
    raise SchedulerError(reason)


def _strict_identifier(value, reason):
    if type(value) is not str or not 1 <= len(value) <= 64:
        _error(reason)
    first = value[0]
    if not (("A" <= first <= "Z") or ("a" <= first <= "z") or
            ("0" <= first <= "9")):
        _error(reason)
    for char in value[1:]:
        if not (("A" <= char <= "Z") or ("a" <= char <= "z") or
                ("0" <= char <= "9") or char in "_.:-"):
            _error(reason)
    return value


def _strict_counter(value, reason, minimum=0, maximum=MAX_COUNTER):
    if type(value) is not int or not minimum <= value <= maximum:
        _error(reason)
    return value


def _strict_bytes_hex(value):
    if type(value) is not bytes or len(value) > MAX_FRAME_BYTES:
        _error("INVALID_RESPONSE_FRAME")
    digits = "0123456789abcdef"
    result = []
    for byte in value:
        result.append(digits[byte >> 4])
        result.append(digits[byte & 15])
    return "".join(result)


def _ensure_codec():
    if (build_read_request is None or decode_response is None or
            validate_block is None or validate_output is None):
        _error("TEMPLATE_CODEC_UNAVAILABLE")


def _validate_template(template):
    if type(template) is not dict:
        _error("INVALID_DEVICE_TEMPLATE")
    expected = frozenset(("template_id", "version", "source_ref", "blocks", "outputs"))
    if set(template.keys()) != expected:
        _error("INVALID_DEVICE_TEMPLATE_FIELDS")
    _strict_identifier(template["template_id"], "INVALID_TEMPLATE_ID")
    _strict_counter(template["version"], "INVALID_TEMPLATE_VERSION", 1)
    if type(template["source_ref"]) is not str or not 1 <= len(template["source_ref"]) <= 512:
        _error("INVALID_TEMPLATE_SOURCE_REF")
    blocks = template["blocks"]
    outputs = template["outputs"]
    if type(blocks) is not list or not 1 <= len(blocks) <= 32:
        _error("INVALID_TEMPLATE_BLOCK_COUNT")
    if type(outputs) is not list or not 1 <= len(outputs) <= MAX_CHANNELS:
        _error("INVALID_TEMPLATE_OUTPUT_COUNT")
    _ensure_codec()
    block_ids = set()
    for block in blocks:
        try:
            validate_block(block)
        except ValueError:
            _error("INVALID_TEMPLATE_BLOCK")
        if block["block_id"] in block_ids:
            _error("DUPLICATE_TEMPLATE_BLOCK")
        block_ids.add(block["block_id"])
    output_keys = set()
    for output in outputs:
        try:
            validate_output(output)
        except ValueError:
            _error("INVALID_TEMPLATE_OUTPUT")
        if output["channel_key"] in output_keys:
            _error("DUPLICATE_TEMPLATE_OUTPUT")
        if output["block_id"] not in block_ids:
            _error("TEMPLATE_OUTPUT_UNKNOWN_BLOCK")
        block = next(item for item in blocks if item["block_id"] == output["block_id"])
        try:
            validate_output(output, block)
        except ValueError:
            _error("INVALID_TEMPLATE_OUTPUT")
        output_keys.add(output["channel_key"])
    return output_keys


def _validate_device(device):
    if type(device) is not dict:
        _error("INVALID_DEVICE")
    required = frozenset(("asset_id", "point_id", "bus_id", "modbus_address",
                          "template", "channels"))
    optional = frozenset(("interval_seconds", "enabled"))
    keys = set(device.keys())
    if not required <= keys or not keys <= required | optional:
        _error("INVALID_DEVICE_FIELDS")
    for key in ("asset_id", "point_id", "bus_id"):
        _strict_identifier(device[key], "INVALID_DEVICE_IDENTIFIER")
    _strict_counter(device["modbus_address"], "INVALID_MODBUS_ADDRESS", 1, 247)
    interval = device.get("interval_seconds", 30)
    _strict_counter(interval, "INVALID_INTERVAL", 1, 86400)
    enabled = device.get("enabled", True)
    if type(enabled) is not bool:
        _error("INVALID_DEVICE_ENABLED")
    output_keys = _validate_template(device["template"])
    channels = device["channels"]
    if type(channels) is not list or not 1 <= len(channels) <= MAX_CHANNELS:
        _error("INVALID_CHANNEL_COUNT")
    channel_ids = set()
    selected = set()
    for channel in channels:
        if type(channel) is not dict:
            _error("INVALID_CHANNEL")
        required_channel = frozenset(("channel_id", "channel_key"))
        optional_channel = frozenset(("binding_revision", "enabled"))
        if (not required_channel <= set(channel.keys()) or
                not set(channel.keys()) <= required_channel | optional_channel):
            _error("INVALID_CHANNEL_FIELDS")
        _strict_identifier(channel["channel_id"], "INVALID_CHANNEL_ID")
        _strict_identifier(channel["channel_key"], "INVALID_CHANNEL_KEY")
        _strict_counter(channel.get("binding_revision", 1),
                        "INVALID_BINDING_REVISION", 1)
        if type(channel.get("enabled", True)) is not bool:
            _error("INVALID_CHANNEL_ENABLED")
        if channel["channel_id"] in channel_ids:
            _error("DUPLICATE_CHANNEL_ID")
        if channel["channel_key"] in selected or channel["channel_key"] not in output_keys:
            _error("INVALID_CHANNEL_SELECTION")
        channel_ids.add(channel["channel_id"])
        selected.add(channel["channel_key"])
    return device


class SerialScheduler:
    """Synchronous, one-UART scheduler with independent device backoff."""

    def __init__(self, uart, clock, devices, config_revision=1, config_epoch=0,
                 timeout_ms=1000, retry_backoff_ms=1000, max_backoff_ms=60000,
                 poll_ms=5, inter_frame_delay_ms=5, bus_id=None,
                 request_builder=None, response_decoder=None):
        for name in ("any", "read", "write"):
            if not callable(getattr(uart, name, None)):
                _error("UART_INTERFACE_INVALID")
        for name in ("ticks_ms", "ticks_diff", "sleep_ms"):
            if not callable(getattr(clock, name, None)):
                _error("CLOCK_INTERFACE_INVALID")
        if type(devices) not in (list, tuple) or len(devices) > MAX_DEVICES:
            _error("DEVICE_CAPACITY_EXCEEDED")
        self.uart = uart
        self.clock = clock
        self.config_revision = _strict_counter(config_revision, "INVALID_CONFIG_REVISION", 1)
        self.config_epoch = _strict_counter(config_epoch, "INVALID_CONFIG_EPOCH")
        self.timeout_ms = _strict_counter(timeout_ms, "INVALID_TIMEOUT_MS", 1, 10000)
        self.retry_backoff_ms = _strict_counter(retry_backoff_ms, "INVALID_RETRY_BACKOFF", 1, 3600000)
        self.max_backoff_ms = _strict_counter(max_backoff_ms, "INVALID_MAX_BACKOFF", 1, 86400000)
        if self.max_backoff_ms < self.retry_backoff_ms:
            _error("INVALID_MAX_BACKOFF")
        self.poll_ms = _strict_counter(poll_ms, "INVALID_POLL_MS", 1, 1000)
        self.inter_frame_delay_ms = _strict_counter(
            inter_frame_delay_ms, "INVALID_INTER_FRAME_DELAY", 0, 1000
        )
        if bus_id is not None:
            _strict_identifier(bus_id, "INVALID_BUS_ID")
        self.bus_id = bus_id
        self.devices = []
        self._states = {}
        seen_assets = set()
        seen_addresses = set()
        for device in devices:
            _validate_device(device)
            asset_id = device["asset_id"]
            if asset_id in seen_assets:
                _error("DUPLICATE_DEVICE_ASSET")
            seen_assets.add(asset_id)
            if self.bus_id is None:
                self.bus_id = device["bus_id"]
            if device["bus_id"] != self.bus_id:
                _error("MULTIPLE_BUSES_UNSUPPORTED")
            key = device["modbus_address"]
            if device.get("enabled", True) and key in seen_addresses:
                _error("MODBUS_ADDRESS_CONFLICT")
            if device.get("enabled", True):
                seen_addresses.add(key)
            self.devices.append(device)
            self._states[asset_id] = {
                "asset_id": asset_id,
                "healthy": True,
                "failure_count": 0,
                "backoff_ms": 0,
                "last_error": None,
                "next_due_ms": 0,
            }
        self.request_builder = request_builder if request_builder is not None else build_read_request
        self.response_decoder = response_decoder if response_decoder is not None else decode_response
        if not callable(self.request_builder) or not callable(self.response_decoder):
            _error("CODEC_INTERFACE_INVALID")
        self.last_run_ms = None

    def _now(self):
        value = self.clock.ticks_ms()
        if type(value) is not int:
            _error("CLOCK_VALUE_INVALID")
        return value

    def _elapsed(self, current, start):
        value = self.clock.ticks_diff(current, start)
        if type(value) is not int:
            _error("CLOCK_DIFF_INVALID")
        return value

    def _flush_uart(self):
        for _ in range(4):
            available = self.uart.any()
            if not available:
                break
            if type(available) is not int or available < 0:
                _error("UART_AVAILABLE_INVALID")
            self.uart.read(min(256, available))
        available = self.uart.any()
        if available:
            _error("UART_NOT_IDLE")

    def _read_frame(self, device, block):
        try:
            request = self.request_builder(device["modbus_address"], block)
        except SchedulerError:
            raise
        except Exception:
            _error("REQUEST_BUILD_FAILED")
        if type(request) is not bytes or len(request) > 8:
            _error("REQUEST_INVALID")
        return self._exchange(request, 5 + block["count"] * 2)

    def _exchange(self, request, expected):
        self._flush_uart()
        if self.inter_frame_delay_ms:
            self.clock.sleep_ms(self.inter_frame_delay_ms)
        written = self.uart.write(request)
        if type(written) is not int or written != len(request):
            _error("UART_WRITE_INCOMPLETE")
        start = self._now()
        data = bytearray()
        # The iteration cap remains finite even if a vendor clock or injected
        # test clock fails to advance while ``sleep_ms`` is called.
        attempts = self.timeout_ms // self.poll_ms + 2
        for _ in range(attempts):
            if self._elapsed(self._now(), start) >= self.timeout_ms:
                break
            available = self.uart.any()
            if type(available) is not int or available < 0:
                _error("UART_AVAILABLE_INVALID")
            if available:
                room = expected - len(data)
                if room <= 0:
                    _error("RESPONSE_FRAME_TOO_LARGE")
                chunk = self.uart.read(min(room, MAX_FRAME_BYTES - len(data)))
                if chunk is None:
                    self.clock.sleep_ms(self.poll_ms)
                    continue
                if type(chunk) not in (bytes, bytearray):
                    _error("UART_READ_INVALID")
                if len(chunk) > room or len(data) + len(chunk) > MAX_FRAME_BYTES:
                    _error("RESPONSE_FRAME_TOO_LARGE")
                if chunk:
                    data.extend(chunk)
                    if len(data) >= 2 and data[1] & 0x80:
                        expected = 5
                    if len(data) >= expected:
                        break
                else:
                    self.clock.sleep_ms(self.poll_ms)
            else:
                self.clock.sleep_ms(self.poll_ms)
        if len(data) != expected:
            _error("SENSOR_RESPONSE_TIMEOUT")
        return bytes(data)

    def address_change(self, bus_id, profile_id, old_address, new_address):
        """Return status and CRC-checked proof for one reviewed FC06 address rule."""
        from template_codec import crc16

        if bus_id != self.bus_id or old_address == new_address:
            _error("ADDRESS_BUS_OR_VALUE_INVALID")
        _strict_counter(old_address, "ADDRESS_INVALID", 1, 247)
        _strict_counter(new_address, "ADDRESS_INVALID", 1, 247)
        if profile_id in ("LD758C_ID_0064_V1", "LD764C_ID_0064_V1"):
            query, register = 250, 100
        elif profile_id == "LD764C_ID_0064_V2":
            query, register = old_address, 100
        elif profile_id == "SOIL5_ID_07D0_V1":
            query, register = old_address, 2000
        elif profile_id == "HK_TH_ID_000A_V1":
            query, register = old_address, 10
        else:
            _error("ADDRESS_PROFILE_UNSUPPORTED")

        target = query if query == 250 else new_address
        steps = ((query, 3, register, 1, bytes((query, 3, 2, 0, old_address))),
                 (query, 6, register, new_address, None),
                 (target, 3, register, 1, bytes((target, 3, 2, 0, new_address))),
                 (new_address, 3, 0, 1, bytes((new_address, 3, 2))))
        requires_power_cycle = profile_id == "HK_TH_ID_000A_V1"
        if requires_power_cycle:
            # The reviewed HK manual says the saved station number takes
            # effect after power cycling. Never repeat the write or pretend
            # a response at the new address is possible before that boundary.
            steps = steps[:2]
        proof = []
        for index, (address, function, start, value, expected) in enumerate(steps):
            try:
                body = bytes((address, function, start >> 8, start & 255, 0, value))
                request = body + crc16(body)
                frame = self._exchange(request, 8 if function == 6 else 7)
                if frame[-2:] != crc16(frame[:-2]) or (
                    frame != request if function == 6 else frame[:len(expected)] != expected
                ):
                    _error("ADDRESS_FRAME_INVALID")
                proof.append(frame)
            except Exception:
                while len(proof) < 4:
                    proof.append(None)
                return (("FAILED" if index == 0 else "UNCERTAIN"),
                        proof[0], proof[1], proof[2], proof[3], index != 0,
                        "ADDRESS_BEFORE_FAILED" if index == 0 else "ADDRESS_READBACK_FAILED")
        if requires_power_cycle:
            return ("UNCERTAIN", proof[0], proof[1], None, None, True,
                    "ADDRESS_POWER_CYCLE_REQUIRED")
        return ("APPLIED", proof[0], proof[1], proof[2], proof[3], True, None)

    def diagnostic_read(self, bus_id, address, function, start, count):
        """One serialized FC03/04 read; never changes the normal device schedule."""
        if bus_id != self.bus_id:
            _error("DIAGNOSTIC_BUS_MISMATCH")
        _strict_counter(address, "INVALID_DIAGNOSTIC_ADDRESS", 1, 247)
        _strict_counter(function, "INVALID_DIAGNOSTIC_FUNCTION", 3, 4)
        if function not in (3, 4):
            _error("INVALID_DIAGNOSTIC_FUNCTION")
        _strict_counter(start, "INVALID_DIAGNOSTIC_START", 0, 65535)
        _strict_counter(count, "INVALID_DIAGNOSTIC_COUNT", 1, 16)
        if start + count > 65536:
            _error("INVALID_DIAGNOSTIC_RANGE")
        block = {"block_id": "diagnostic", "function": function, "start": start, "count": count}
        frame = self._read_frame({"modbus_address": address}, block)
        raw = _strict_bytes_hex(frame)
        if (
            len(frame) != 5 + 2 * count or frame[0] != address
            or frame[1] != function or frame[2] != 2 * count
        ):
            return {"raw_frame_hex": raw, "error_code": "DIAGNOSTIC_FRAME_INVALID"}
        try:
            from template_codec import crc16
        except ImportError:
            _error("TEMPLATE_CODEC_UNAVAILABLE")
        if frame[-2:] != crc16(frame[:-2]):
            return {"raw_frame_hex": raw, "error_code": "DIAGNOSTIC_CRC_INVALID"}
        return {"raw_frame_hex": raw, "error_code": None}

    def _output_map(self, device):
        return {item["channel_key"]: item for item in device["template"]["outputs"]}

    def _events_for_frame(self, device, block, frame, values):
        if type(values) is not dict:
            _error("DECODER_RESULT_INVALID")
        output_map = self._output_map(device)
        events = []
        for channel in device["channels"]:
            if not channel.get("enabled", True):
                continue
            key = channel["channel_key"]
            if key not in values:
                continue
            output = output_map[key]
            events.append({
                "asset_id": device["asset_id"],
                "point_id": device["point_id"],
                "channel_id": channel["channel_id"],
                "channel_key": key,
                "binding_revision": channel.get("binding_revision", 1),
                "config_epoch": self.config_epoch,
                "config_revision": self.config_revision,
                "metric_code": output["metric_code"],
                "unit": output["unit"],
                "value": values[key],
                "raw_frame_hex": _strict_bytes_hex(frame),
                "block_id": block["block_id"],
            })
        return events

    def _poll_device(self, device):
        events = []
        errors = []
        for block in device["template"]["blocks"]:
            try:
                frame = self._read_frame(device, block)
                values = self.response_decoder(
                    frame,
                    device["modbus_address"],
                    block,
                    device["template"]["outputs"],
                )
                events.extend(self._events_for_frame(device, block, frame, values))
            except Exception as error:
                errors.append(error)
        return events, errors

    def _schedule_success(self, state, now):
        state["healthy"] = True
        state["failure_count"] = 0
        state["backoff_ms"] = 0
        state["last_error"] = None
        # The interval is read from the immutable primitive device mapping at
        # scheduling time; no mutable state is written into that mapping.
        return now

    def _error_text(self, error):
        reason = getattr(error, "reason_code", None)
        if type(reason) is str and reason:
            return reason
        return type(error).__name__

    def _schedule_failure(self, state, device, now, error):
        state["healthy"] = False
        state["failure_count"] += 1
        exponent = state["failure_count"] - 1
        delay = self.retry_backoff_ms
        for _ in range(min(exponent, 20)):
            if delay >= self.max_backoff_ms:
                break
            delay = min(self.max_backoff_ms, delay * 2)
        state["backoff_ms"] = delay
        state["last_error"] = self._error_text(error)
        interval_ms = device.get("interval_seconds", 30) * 1000
        return now + max(interval_ms, delay)

    def step(self, now_ms=None):
        """Poll every device due at ``now_ms`` and return channel events."""
        if now_ms is None:
            now_ms = self._now()
        else:
            _strict_counter(now_ms, "INVALID_NOW_MS")
        events = []
        self.last_run_ms = now_ms
        for device in self.devices:
            state = self._states[device["asset_id"]]
            if not device.get("enabled", True):
                continue
            if self._elapsed(now_ms, state["next_due_ms"]) < 0:
                continue
            values, errors = self._poll_device(device)
            events.extend(values)
            current = self._now()
            if errors:
                state["next_due_ms"] = self._schedule_failure(state, device, current, errors[-1])
            else:
                self._schedule_success(state, current)
                state["next_due_ms"] = current + device.get("interval_seconds", 30) * 1000
        return events

    run_once = step

    def replace_devices(self, devices, config_revision=None, config_epoch=None):
        """Validate and atomically replace the next scan snapshot.

        The caller invokes this only after the raw configuration has passed
        control validation.  A fresh state map prevents stale backoff from a
        removed asset leaking into a new binding, while the UART object and
        codec injections remain unchanged.
        """
        candidate = SerialScheduler(
            self.uart,
            self.clock,
            devices,
            config_revision=self.config_revision if config_revision is None else config_revision,
            config_epoch=self.config_epoch if config_epoch is None else config_epoch,
            timeout_ms=self.timeout_ms,
            retry_backoff_ms=self.retry_backoff_ms,
            max_backoff_ms=self.max_backoff_ms,
            poll_ms=self.poll_ms,
            inter_frame_delay_ms=self.inter_frame_delay_ms,
            bus_id=self.bus_id,
            request_builder=self.request_builder,
            response_decoder=self.response_decoder,
        )
        self.devices = candidate.devices
        self._states = candidate._states
        self.bus_id = candidate.bus_id
        self.config_revision = candidate.config_revision
        self.config_epoch = candidate.config_epoch
        self.last_run_ms = None
        return self.state()

    def state(self, asset_id=None):
        """Return detached health/backoff state for one or all devices."""
        if asset_id is None:
            return {key: dict(value) for key, value in self._states.items()}
        _strict_identifier(asset_id, "INVALID_DEVICE_ASSET")
        if asset_id not in self._states:
            _error("UNKNOWN_DEVICE_ASSET")
        return dict(self._states[asset_id])

    def reset_device(self, asset_id):
        """Forget one device's backoff without changing its configuration."""
        _strict_identifier(asset_id, "INVALID_DEVICE_ASSET")
        if asset_id not in self._states:
            _error("UNKNOWN_DEVICE_ASSET")
        state = self._states[asset_id]
        state["healthy"] = True
        state["failure_count"] = 0
        state["backoff_ms"] = 0
        state["last_error"] = None
        state["next_due_ms"] = 0


Scheduler = SerialScheduler


__all__ = (
    "MAX_CHANNELS", "MAX_DEVICES", "MAX_FRAME_BYTES", "Scheduler",
    "SchedulerError", "SerialScheduler", "SerialSchedulerError",
)
