"""USR-SS010-TH read-only driver; compatible with MicroPython and CPython.

Negative temperatures are deliberately rejected until the contradictory
manufacturer encoding description has been verified with a real device.
"""


class SensorError(Exception):
    pass


def crc16(data):
    value = 0xffff
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0xa001 if value & 1 else value >> 1
    return bytes((value & 255, value >> 8))


def read_request(address=1):
    if type(address) is not int or not 1 <= address <= 247:
        raise ValueError("address must be 1..247")
    body = bytes((address, 3, 0, 0, 0, 2))
    return body + crc16(body)


def decode_response(frame, address=1, register_order='moisture_temperature'):
    read_request(address)
    if register_order not in ('moisture_temperature', 'temperature_moisture'):
        raise ValueError('unknown register order')
    if len(frame) < 5 or crc16(frame[:-2]) != frame[-2:]:
        raise SensorError("invalid length or CRC")
    if frame[0] != address:
        raise SensorError("wrong sensor address")
    if frame[1] == 0x83 and len(frame) == 5:
        raise SensorError("Modbus exception %d" % frame[2])
    if len(frame) != 9 or frame[1] != 3 or frame[2] != 4:
        raise SensorError("unexpected response format")
    humidity = (frame[3] << 8) | frame[4]
    temperature = (frame[5] << 8) | frame[6]
    if register_order == 'temperature_moisture':
        temperature, humidity = humidity, temperature
    if temperature & 0x8000:
        raise SensorError("negative temperature encoding not yet verified")
    if humidity > 1000 or temperature > 800:
        raise SensorError("measurement outside documented range")
    return {"soil_moisture_percent": humidity / 10,
            "soil_temperature_c": temperature / 10}


def read_once(uart, clock, address=1, timeout_ms=1000,
              register_order='moisture_temperature'):
    """One bounded transaction; caller must serialize all bus access."""
    if not 1 <= timeout_ms <= 10000:
        raise ValueError("timeout_ms must be 1..10000")
    if register_order not in ('moisture_temperature', 'temperature_moisture'):
        raise ValueError('unknown register order')
    # A noisy bus must not create an infinite flush loop.
    for _ in range(4):
        if not uart.any():
            break
        uart.read(256)
    if uart.any():
        raise SensorError("bus not idle")
    clock.sleep_ms(5)  # at least 3.5 character times at 9600 8N1
    request = read_request(address)
    if uart.write(request) != len(request):
        raise SensorError("incomplete UART write")
    start = clock.ticks_ms()
    buffer = bytearray()
    while clock.ticks_diff(clock.ticks_ms(), start) < timeout_ms:
        chunk = uart.read(32)
        if chunk:
            buffer.extend(chunk)
            expected = 5 if len(buffer) >= 2 and buffer[1] == 0x83 else 9
            if len(buffer) >= expected:
                return decode_response(bytes(buffer), address, register_order)
        clock.sleep_ms(5)
    raise SensorError("sensor response timeout")
