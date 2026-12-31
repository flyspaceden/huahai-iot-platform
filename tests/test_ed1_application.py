"""Controller integration with real queue/session and deterministic adapters."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'firmware/ed1_v1'))
from application import Application
from mqtt_outbox import Outbox
from mqtt_session import Session
from soil_sensor import SensorError

# 二版程序也有 application、mqtt_outbox：一版的导入完就让出名字，不然二版按名字取到的是一版
del sys.modules["application"], sys.modules["mqtt_outbox"]


class Clock:
    def gmtime(self, seconds): return (1970,)
    def time(self): return 1800000000


class Runtime:
    ready = True
    def prepare(self): return self.ready


class Client:
    offline = False
    receipt = None
    def set_callback(self, callback): self.callback = callback
    def connect(self):
        if self.offline: raise OSError('offline')
    def subscribe(self, topic, qos): pass
    def check_msg(self):
        if self.receipt:
            self.callback(*self.receipt)
            self.receipt = None
    def publish(self, topic, payload, retain, qos):
        assert qos == 1 and retain is False
    def ping(self): pass
    def disconnect(self): pass


@pytest.fixture
def system(tmp_path):
    box = Outbox(str(tmp_path / 'queue.json'), 'ed1-yangjiang-01', limit=2)
    runtime, client = Runtime(), Client()
    session = Session(box, lambda: client, tls_verified=True)
    app = Application(lambda: {'soil_temperature_c': 25, 'soil_moisture_percent': 40},
                      Clock(), runtime, box, session)
    return app, box, runtime, client


def test_sample_is_durable_and_moisture_blocked(system):
    app, box, _, _ = system
    assert 'OBSERVATION_QUEUED' in app.step(0)
    restored = Outbox(box.path, box.node_id)
    assert restored.items == box.items
    assert [i['payload']['code'] for i in box.items] == [41301]
    app.step(1)
    assert len(box.items) == 1


def test_no_clock_no_timestamp_or_upload(system):
    app, box, runtime, _ = system
    runtime.ready = False
    assert app.step(0) == ['LOCAL_ONLY_CLOCK_UNVERIFIED']
    assert not box.items
    runtime.ready = True
    assert 'OBSERVATION_QUEUED' in app.step(30)


def test_offline_queue_full_then_receipt_recovers(system):
    app, box, _, client = system
    client.offline = True
    app.step(0); app.step(10)
    saved = list(box.items)
    assert 'QUEUE_FULL_COLLECTION_PAUSED' in app.step(20)
    assert box.items == saved
    client.offline = False
    client.receipt = (b'huahai/v1/devices/ed1-yangjiang-01/receipts',
                      ('{"status":"STORED","message_id":"' + saved[0]['message_id'] + '"}').encode())
    assert 'OBSERVATION_QUEUED' in app.step(30)
    assert len(box.items) == 2
    assert saved[0] not in box.items


def test_bad_sensor_does_not_enqueue(system):
    app, box, _, _ = system
    def broken(): raise SensorError('CRC')
    app.sample = broken
    assert 'SENSOR_READ_FAILED' in app.step(0)
    assert not box.items


def test_storage_failure_stops_controller(system, monkeypatch):
    app, box, _, _ = system
    def failed(*args):
        box.failed = True
        raise OSError('disk')
    monkeypatch.setattr(box, '_commit', failed)
    with pytest.raises(OSError): app.step(0)
    with pytest.raises(OSError): app.step(1)


def test_moisture_requires_explicit_verified_unit(system):
    app, box, _, _ = system
    app.moisture_unit_verified = True
    app.step(0)
    assert [i['payload']['code'] for i in box.items] == [41301, 41302]


def test_clock_failure_stops_upload(system):
    app, box, _, _ = system
    app.clock.time = lambda: 0
    with pytest.raises(ValueError): app.step(0)
    assert not box.items


def test_two_metrics_can_drain_a_thirty_second_window(tmp_path):
    box = Outbox(str(tmp_path / 'paired.json'), 'ed1-yangjiang-01')
    for i in range(3):
        box.enqueue_sample(41301, 28.7, 1800000000 + i * 10)
        box.enqueue_sample(41302, 17.6, 1800000000 + i * 10, moisture_unit_verified=True)
    sent = []
    class Publisher:
        def publish(self, topic, payload, retain, qos):
            assert qos == 1 and not retain
            sent.append(payload)
    box.publish_pending(Publisher(), limit=8)
    assert len(sent) == 6
    assert len(box.items) == 6  # Transmission alone is never a storage receipt.
