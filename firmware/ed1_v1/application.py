"""Hardware-independent acquisition/upload coordinator.

runtime.prepare() is a bounded board adapter operation: restore network and
synchronize UTC if needed. It returns True only while UTC is trustworthy.
runtime.mqtt_factory() must supply a CA/hostname-verifying, timeout-bounded
client. The adapter is deliberately not guessed from generic MicroPython APIs.
"""
from soil_sensor import SensorError
from telemetry_clock import unix_seconds


class Application:
    def __init__(self, sample, clock, runtime, outbox, session, interval=10,
                 moisture_unit_verified=False):
        if type(interval) is not int or not 2 <= interval <= 3600:
            raise ValueError('sample interval must be 2..3600 seconds')
        self.sample, self.clock, self.runtime = sample, clock, runtime
        self.outbox, self.session = outbox, session
        self.interval = interval
        self.moisture_unit_verified = moisture_unit_verified is True
        self.sample_at = 0
        self.prepare_at = 0
        self.synchronized = False

    def step(self, seconds):
        events = []
        if seconds >= self.prepare_at:
            self.prepare_at = seconds + 30
            try:
                self.synchronized = self.runtime.prepare() is True
            except OSError:
                self.synchronized = False
                events.append('NETWORK_OR_CLOCK_UNAVAILABLE')
        # Receipt processing runs even when acquisition fails or the queue is
        # full. Queue I/O uncertainty propagates; never continue on lost state.
        if self.outbox.failed:
            raise OSError('queue state uncertain; reload required')
        if self.synchronized:
            unix_seconds(self.clock, synchronized=True)
            events.append(self.session.step(seconds))
            if self.outbox.failed:
                raise OSError('queue state uncertain; reload required')
        if seconds < self.sample_at:
            return events
        self.sample_at = seconds + self.interval
        needed = 2 if self.moisture_unit_verified else 1
        if self.synchronized and len(self.outbox.items) + needed > self.outbox.limit:
            events.append('QUEUE_FULL_COLLECTION_PAUSED')
            return events
        try:
            values = self.sample()
        except (SensorError, OSError):
            events.append('SENSOR_READ_FAILED')
            return events
        if not self.synchronized:
            # Do not invent an observation timestamp or backdate later.
            events.append('LOCAL_ONLY_CLOCK_UNVERIFIED')
            return events
        timestamp = unix_seconds(self.clock, synchronized=True)
        self.outbox.enqueue_sample(41301, values['soil_temperature_c'], timestamp)
        if self.moisture_unit_verified:
            self.outbox.enqueue_sample(41302, values['soil_moisture_percent'],
                                       timestamp, moisture_unit_verified=True)
        events.append('OBSERVATION_QUEUED')
        return events
