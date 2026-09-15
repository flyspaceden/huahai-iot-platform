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
    def test_yangjiang_captured_frames(self):
        captures = [
            ('010304011a0000da08', 28.2, 0),
            ('010304011800007bc8', 28.0, 0),
            ('010304011900002a08', 28.1, 0),
            ('01030401180305bb3b', 28.0, 77.3),
            ('0103040140031d3ae2', 32.0, 79.7),
            ('0103040142031d9b22', 32.2, 79.7),
            ('010304014503112ae6', 32.5, 78.5),
            ('0103040147031d8b23', 32.7, 79.7),
            ('0103040149031deae0', 32.9, 79.7),
            ('010304014a03191b23', 33.0, 79.3),
            ('010304014b03114b25', 33.1, 78.5),
            ('010304014c0311fae4', 33.2, 78.5),
            ('010304014e031d5b21', 33.4, 79.7),
        ]
        for raw, temperature, moisture in captures:
            with self.subTest(raw=raw):
                self.assertEqual(sensor.decode_response(bytes.fromhex(raw),
                                 register_order='temperature_moisture'),
                                 {'soil_temperature_c': temperature,
                                  'soil_moisture_percent': moisture})

    def test_alternate_order_guards(self):
        for raw in ['01 03 04 FF 3D 00 10', '01 03 04 03 21 00 10',
                    '01 03 04 00 10 03 E9']:
            with self.assertRaises(sensor.SensorError):
                sensor.decode_response(frame(raw), register_order='temperature_moisture')
        with self.assertRaises(ValueError):
            sensor.decode_response(frame('01 03 04 00 10 00 10'), register_order='guess')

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
        captured = bytes.fromhex('010304014e031d5b21')
        result = sensor.read_once(UART([captured[:4], captured[4:]]), Clock(),
                                  register_order='temperature_moisture')
        self.assertEqual(result, {'soil_temperature_c': 33.4,
                                  'soil_moisture_percent': 79.7})
        with self.assertRaises(sensor.SensorError):
            sensor.read_once(UART([]), Clock(), timeout_ms=25)
