"""Safe local default; cloud mode requires a verified board runtime adapter."""
import time
from soil_sensor import read_once, SensorError

ADDRESS = 1
INTERVAL_MS = 10000
# This Yangjiang specimen: desk/hand raw-frame comparison on 2026-09-15.
# Not a universal change to the supplied manufacturer's register table.
REGISTER_ORDER = 'temperature_moisture'
DEINIT_ON_EXIT = False  # Temporary ED1 V1 debug workaround, root cause unconfirmed.


def run(runtime=None):
    from machine import UART
    if runtime is not None and getattr(runtime, 'tls_verified', False) is not True:
        raise ValueError('board TLS adapter has not been verified')
    # Board-specific factory firmware supplies UART2 RS485 routing.
    uart = UART(2, baudrate=9600, bits=8, parity=None, stop=1, timeout=20)
    try:
        if runtime is not None:
            from application import Application
            from mqtt_outbox import Outbox
            from mqtt_session import Session
            from telemetry_clock import MonotonicSeconds
            box = Outbox('telemetry-queue.json', 'ed1-yangjiang-01')
            session = Session(box, runtime.mqtt_factory, tls_verified=True)
            app = Application(lambda: read_once(uart, time, ADDRESS,
                                               register_order=REGISTER_ORDER), time,
                              runtime, box, session)
            monotonic = MonotonicSeconds(time)
            print('ED1 V1: Yangjiang upload controller; moisture upload disabled')
            while True:
                for event in app.step(monotonic.now()):
                    print(event)
                time.sleep_ms(100)
        print("ED1 V1: local soil sensor test; MQTT disabled")
        while True:
            try:
                print(read_once(uart, time, ADDRESS, register_order=REGISTER_ORDER))
            except (SensorError, OSError) as error:
                print("SENSOR_READ_FAILED:", str(error))
            time.sleep_ms(INTERVAL_MS)
    finally:
        if DEINIT_ON_EXIT:
            uart.deinit()


if __name__ == "__main__":
    run()
