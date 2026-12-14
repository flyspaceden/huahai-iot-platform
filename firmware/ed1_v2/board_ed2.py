"""ED2（HaaS506-ED2）板级支持：接口供电、两路 485 的引脚、收发切换、滤杂字节。

只打进 ED2 的程序包。对外仍是串口的 any / read / write，轮询器不用改。
"""

from template_codec import crc16

HARDWARE = "ED2-V1"
_MACHINE_PREFIX = "HaaS506-ED2 "
_INTERFACE_POWER_PIN = 40
# 总线名，串口号，发，收，切换
PORTS = (("rs485-1", 1, 33, 34, 35), ("rs485-2", 2, 38, 39, 37))

_SETTLE_US = 200
_MAX_STRAY = 16
_CHUNK = 256
_BUFFER = _MAX_STRAY + 255


class BoardError(ValueError):
    def __init__(self, reason_code):
        self.reason_code = reason_code


def _expected_answer(request):
    """请求对应的 (地址, 功能码, 整帧长度)；不认识的请求不过滤。"""
    if len(request) >= 6:
        if request[1] in (3, 4):
            return request[0], request[1], 5 + 2 * (request[4] << 8 | request[5])
        if request[1] in (6, 16):
            return request[0], request[1], 8
    return None


class BoardUart:
    """一路 485。发送时切换方向；接收时丢掉回答前面的杂字节。"""

    def __init__(self, uart, direction, clock, tx, rx, baudrate, reopen=None):
        self._uart = uart  # None：开机时没打开，init 时用 reopen 再开
        self._reopen = reopen
        self._direction = direction
        self._clock = clock
        self._tx = tx
        self._rx = rx
        self._baudrate = baudrate
        self._reset(None)

    def _reset(self, expected):
        # None 表示原样放行。
        self._expected = expected
        self._buffer = b""

    def init(self, baudrate, bits, parity, stop, timeout):
        if self._uart is None:
            self._uart = self._reopen()
        # 不带 tx/rx 会回到默认引脚。
        self._uart.init(baudrate=baudrate, bits=bits, parity=parity, stop=stop,
                        tx=self._tx, rx=self._rx, timeout=timeout)
        self._baudrate = baudrate
        self._reset(None)

    def _drain(self):
        for _ in range(4):
            waiting = self._uart.any()
            if not waiting:
                break
            self._uart.read(min(_CHUNK, waiting))

    def write(self, data):
        self._drain()
        self._reset(_expected_answer(data))
        clock = self._clock
        try:
            self._direction.value(1)
            clock.sleep_us(_SETTLE_US)
            written = self._uart.write(data)
            limit = len(data) * 10 * 1000000 // self._baudrate * 4
            begin = clock.ticks_us()
            while not self._uart.txdone():
                if clock.ticks_diff(clock.ticks_us(), begin) >= limit:
                    break
        finally:
            # 不放手的话，探头的回答进不来，这一路也一直被占着。
            self._direction.value(0)
        return written

    def _filter(self):
        """找到校验正确的整帧才放行。

        只看开头两字节不够：地址和功能码相同的探头（3、4），杂字节正好等于地址时会错位。
        """
        data = self._buffer
        address, function, size = self._expected
        first = None
        waiting = False
        for start in range(min(_MAX_STRAY + 1, len(data) - 1)):
            if data[start] != address or data[start + 1] not in (function, function | 0x80):
                continue
            end = start + (size if data[start + 1] == function else 5)
            if end > len(data):
                waiting = True
            elif crc16(data[start:end - 2]) == data[end - 2:end]:
                first, waiting = start, False
                break
            elif first is None:
                first = start
        if first is not None and not waiting:
            # 都到齐却没有一个校验正确时，从第一个放行，由轮询器报校验错。
            self._expected = None
            self._buffer = data[first:]

    def any(self):
        waiting = min(_BUFFER - len(self._buffer), self._uart.any())
        if waiting:
            self._buffer += self._uart.read(waiting) or b""
            if self._expected is not None:
                self._filter()
        return len(self._buffer) if self._expected is None else 0

    def read(self, n):
        if not self.any():
            return None
        data = self._buffer[:n]
        self._buffer = self._buffer[n:]
        return data


def open_ports(machine=None, os_module=None, clock=None):
    """核对板型，给接口上电，打开两路串口；返回 [(总线名, BoardUart), ...]。

    一路打不开不拖累另一路：照样返回它，init 时再开一次。
    """
    if os_module is None:
        import os as os_module
    if not os_module.uname().machine.startswith(_MACHINE_PREFIX):
        raise BoardError("BOARD_MISMATCH")
    if machine is None:
        import machine
    if clock is None:
        import time as clock
    output = machine.Pin.OUT
    machine.Pin(_INTERFACE_POWER_PIN, output, value=1)
    directions = [machine.Pin(item[4], output, value=0) for item in PORTS]
    result = []
    for (name, number, tx, rx, _de), direction in zip(PORTS, directions):  # noqa: B905 - MicroPython 没有 strict
        def reopen(number=number, tx=tx, rx=rx):
            return machine.UART(number, baudrate=9600, bits=8, parity=None, stop=1, tx=tx, rx=rx, timeout=0)

        try:
            uart = reopen()
        except Exception:
            uart = None
        result.append((name, BoardUart(uart, direction, clock, tx, rx, 9600, reopen)))
    return result
