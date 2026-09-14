import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('mqtt_session', Path(__file__).resolve().parents[1] / 'firmware/ed1_v1/mqtt_session.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class Box:
    node_id = 'test-node'
    def receipt(self, topic, raw): pass
    def publish_pending(self, client): client.events.append('publish')


class Client:
    def __init__(self): self.events = []
    def set_callback(self, cb): self.events.append('callback')
    def connect(self): self.events.append('connect')
    def subscribe(self, topic, qos):
        assert topic == b'huahai/v1/devices/test-node/receipts' and qos == 1
        self.events.append('subscribe')
    def check_msg(self): self.events.append('check')
    def ping(self): self.events.append('ping')
    def disconnect(self): self.events.append('disconnect')


class SessionTests(unittest.TestCase):
    def test_transport_gate(self):
        with self.assertRaises(ValueError): mod.Session(Box(), Client)

    def test_publish_and_heartbeat_schedule(self):
        client = Client()
        session = mod.Session(Box(), lambda: client, tls_verified=True)
        self.assertEqual(session.step(0), 'CONNECTED')
        self.assertLess(client.events.index('subscribe'), client.events.index('publish'))
        session.step(1); session.step(20); session.step(30)
        self.assertEqual(client.events.count('publish'), 2)
        self.assertEqual(client.events.count('ping'), 1)

    def test_failed_connection_backoff_and_cap(self):
        def failed(): raise OSError('offline')
        session = mod.Session(Box(), failed, tls_verified=True)
        now = 0
        for expected in [1, 2, 4, 8, 16, 32, 60, 60]:
            self.assertEqual(session.step(now), 'RETRY')
            self.assertEqual(session.retry_at, now + expected)
            self.assertEqual(session.step(now + .5), 'BACKOFF')
            now = session.retry_at

    def test_broken_socket_replaced(self):
        first = Client()
        second = Client()
        clients = iter([first, second])
        session = mod.Session(Box(), lambda: next(clients), tls_verified=True)
        session.step(0)
        def broken(): raise OSError('socket lost')
        first.check_msg = broken
        self.assertEqual(session.step(1), 'RETRY')
        self.assertIn('disconnect', first.events)
        self.assertEqual(session.step(2), 'CONNECTED')
        self.assertIn('subscribe', second.events)
