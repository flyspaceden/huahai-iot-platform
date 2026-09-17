"""Safe local default; cloud mode requires a verified board runtime adapter."""
import time
from soil_sensor import read_once, SensorError

ADDRESS = 1
INTERVAL_MS = 10000
# This Yangjiang specimen: desk/hand raw-frame comparison on 2026-09-15.
# Not a universal change to the supplied manufacturer's register table.
REGISTER_ORDER = 'temperature_moisture'
# User selected the manufacturer's volume-fraction definition. The conflicting
# %RH table label is documented; this is not a calibration/accuracy claim.
MOISTURE_BASIS = 'manufacturer_volume_fraction'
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
            class LoggedOutbox(Outbox):
                def publish_pending(self, client, limit=8):
                    # Two samples every 10s need >=6 slots each 30s window.
                    return super().publish_pending(client, limit=limit)

                def receipt(self, topic, raw):
                    stored = super().receipt(topic, raw)
                    if stored:
                        print('STORED_CONFIRMED; pending=', len(self.items))
                    return stored
            box = LoggedOutbox('telemetry-queue.json', 'ed1-yangjiang-01')
            session = Session(box, runtime.mqtt_factory, tls_verified=True)
            def sample():
                values = read_once(uart, time, ADDRESS, register_order=REGISTER_ORDER)
                print('TEMPERATURE_C', values['soil_temperature_c'])
                print('SOIL_MOISTURE_PERCENT_MANUAL', values['soil_moisture_percent'])
                return values
            app = Application(sample, time, runtime, box, session,
                              moisture_unit_verified=MOISTURE_BASIS == 'manufacturer_volume_fraction')
            monotonic = MonotonicSeconds(time)
            print('ED1 V1: temperature + moisture enabled; manual volume definition; calibration unverified')
            previous = None
            while True:
                for event in app.step(monotonic.now()):
                    if event not in ('CONNECTED', 'BACKOFF', 'RETRY'):
                        print(event)
                    elif previous != event:
                        print(event)
                        previous = event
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
    try:
        import device_config
    except ImportError:
        device_config = None
    if device_config is not None and device_config.UPLOAD_ENABLED is True:
        from wifi_runtime import Runtime
        run(Runtime(device_config))
    else:
        run()
