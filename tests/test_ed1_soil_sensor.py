import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / 'firmware/ed1_v1/soil_sensor.py'
spec = importlib.util.spec_from_file_location('soil_sensor', path)
sensor = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sensor)


def frame(body):
    data = bytes.fromhex(body)
    return data + sensor.crc16(data)


class DriverTests(unittest.TestCase):
    def test_request(self):
        self.assertEqual(sensor.read_request(), bytes.fromhex('01 03 00 00 00 02 C4 0B'))

    def test_positive(self):
        self.assertEqual(sensor.decode_response(frame('01 03 04 02 AA 01 07')),
                         {'soil_moisture_percent': 68.2, 'soil_temperature_c': 26.3})

    def test_invalid_frames(self):
        for body in ['02 03 04 00 10 00 B0', '01 04 04 00 10 00 B0',
                     '01 03 02 00 10', '01 83 02', '01 03 04 03 E9 00 00',
                     '01 03 04 00 10 FF 3D', '01 03 04 00 10 03 21']:
            with self.subTest(body=body), self.assertRaises(sensor.SensorError):
                sensor.decode_response(frame(body))

    def test_crc_and_extra_bytes(self):
        good = frame('01 03 04 00 10 00 B0')
        for bad in [b'', good[:-1], good[:-1] + bytes((good[-1] ^ 1,)), good + b'\x00']:
            with self.assertRaises(sensor.SensorError):
                sensor.decode_response(bad)

    def test_address(self):
        for value in [0, 248, True, '1']:
            with self.assertRaises(ValueError):
                sensor.read_request(value)

    def test_fragmented_response_and_timeout(self):
        class Clock:
            tick = 0
            def ticks_ms(self): return self.tick
            def ticks_diff(self, a, b): return a - b
            def sleep_ms(self, n): self.tick += n
        class UART:
            def __init__(self, chunks): self.chunks = chunks
            def any(self): return 0
            def write(self, data): return len(data)
            def read(self, size): return self.chunks.pop(0) if self.chunks else None
        good = frame('01 03 04 02 AA 01 07')
        result = sensor.read_once(UART([good[:2], None, good[2:5], good[5:]]), Clock())
        self.assertEqual(result['soil_temperature_c'], 26.3)
        with self.assertRaises(sensor.SensorError):
            sensor.read_once(UART([]), Clock(), timeout_ms=25)
