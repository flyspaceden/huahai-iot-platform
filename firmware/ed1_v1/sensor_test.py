"""Manual local test for the Yangjiang specimen; no MQTT or configuration writes."""
import time
from machine import UART
from soil_sensor import read_once, SensorError

uart = UART(2, baudrate=9600, bits=8, parity=None, stop=1, timeout=20)
print('YANGJIANG_TEMP_REGISTER_0_V1; moisture unit/calibration unverified')
for i in range(10):
    try:
        values = read_once(uart, time, 1, register_order='temperature_moisture')
        print('reading', i + 1, values)
    except (SensorError, OSError) as error:
        print('SENSOR_READ_FAILED', repr(error))
    time.sleep_ms(2000)
# Deliberately no deinit: compare with the successful raw-frame test.
# This is a diagnostic workaround, not proof of a firmware deinit defect.
print('TEST_DONE_NO_MQTT_NO_DEINIT')
