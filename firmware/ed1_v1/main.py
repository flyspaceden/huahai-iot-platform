"""Local acquisition only. No MQTT, relay control or firmware flashing."""
import time
from machine import UART
from soil_sensor import read_once, SensorError

ADDRESS = 1
INTERVAL_MS = 10000


def run():
    # Board-specific factory firmware supplies UART2 RS485 routing.
    uart = UART(2, baudrate=9600, bits=8, parity=None, stop=1, timeout=20)
    print("ED1 V1: local soil sensor test; MQTT disabled")
    try:
        while True:
            try:
                print(read_once(uart, time, ADDRESS))
            except (SensorError, OSError) as error:
                print("SENSOR_READ_FAILED:", str(error))
            time.sleep_ms(INTERVAL_MS)
    finally:
        uart.deinit()


if __name__ == "__main__":
    run()
