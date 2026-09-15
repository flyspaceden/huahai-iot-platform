import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('mqtt_outbox', Path(__file__).resolve().parents[1] / 'firmware/ed1_v1/mqtt_outbox.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = str(Path(self.temp.name) / 'queue.json')
        self.box = mod.Outbox(self.path, 'pilot-ed1-001', limit=2)

    def add(self, key='sample-1'):
        self.box.enqueue(key, 41301, 26.3, 1789400000)

    def test_restart_and_receipts(self):
        self.add()
        box = mod.Outbox(self.path, 'pilot-ed1-001', limit=2)
        topic = b'huahai/v1/devices/pilot-ed1-001/receipts'
        for status in ['QUEUED', 'RETRY', 'REJECTED']:
            self.assertFalse(box.receipt(topic, json.dumps({'message_id': 'sample-1', 'status': status}).encode()))
        raw = b'{"message_id":"sample-1","status":"STORED"}'
        self.assertFalse(box.receipt(b'other/receipts', raw))
        self.assertTrue(box.receipt(topic, raw))
        self.assertEqual(mod.Outbox(self.path, 'pilot-ed1-001').items, [])

    def test_publish_is_not_storage_ack(self):
        self.add()
        calls = []
        class Client:
            def publish(self, *args, **kwargs): calls.append((args, kwargs))
        self.box.publish_pending(Client())
        self.box.publish_pending(Client())
        self.assertEqual(calls[0], calls[1])
        self.assertEqual(calls[0][1], {'retain': False, 'qos': 1})
        self.assertEqual(len(self.box.items), 1)

    def test_bound_and_idempotency(self):
        self.add(); self.add()
        with self.assertRaises(ValueError): self.box.enqueue('sample-1', 41301, 20, 1789400000)
        self.add('sample-2')
        with self.assertRaises(ValueError): self.add('sample-3')
        self.assertEqual(len(self.box.items), 2)

    def test_fail_closed(self):
        for value in [float('nan'), float('inf'), True, 81]:
            with self.assertRaises(ValueError): self.box.enqueue('x', 41301, value, 1789400000)
        with self.assertRaises(ValueError): self.box.enqueue('x', 41302, 60, 1789400000)
        with self.assertRaises(ValueError): self.box.enqueue('x', 41301, 20, 100)
        self.add()
        with self.assertRaises(ValueError): mod.Outbox(self.path, 'other')

    def test_corruption_preserved(self):
        Path(self.path).write_text('{broken')
        with self.assertRaises(ValueError): mod.Outbox(self.path, 'pilot-ed1-001')
        self.assertEqual(Path(self.path).read_text(), '{broken')

    def test_real_server_parser(self):
        from huahai_iot.mqtt_payload_adapter import parse_mqtt_payload
        from huahai_iot.protocol import SourceType
        self.add()
        result = parse_mqtt_payload('huahai/v1/devices/pilot-ed1-001/telemetry',
            json.dumps(self.box.items[0]).encode(), source_type=SourceType.TEST_GENERATOR,
            received_at=1789400000)
        self.assertEqual(result.message_id, 'sample-1')

    def test_unacknowledged_head_does_not_starve_tail(self):
        self.add(); self.add('sample-2')
        sent = []
        class Client:
            def publish(self, topic, raw, **kwargs): sent.append(json.loads(raw)['message_id'])
        self.box.publish_pending(Client(), limit=1)
        self.box.publish_pending(Client(), limit=1)
        self.assertEqual(sent, ['sample-1', 'sample-2'])

    def test_generated_ids_survive_ack_and_restart(self):
        first = self.box.enqueue_sample(41301, 25, 1789400000)
        topic = b'huahai/v1/devices/pilot-ed1-001/receipts'
        self.box.receipt(topic, json.dumps({'message_id': first, 'status': 'STORED'}).encode())
        reloaded = mod.Outbox(self.path, 'pilot-ed1-001')
        second = reloaded.enqueue_sample(41301, 26, 1789400001)
        self.assertNotEqual(first, second)
        self.assertEqual(reloaded.next_sequence, 2)
        self.assertEqual(first.rsplit('-', 1)[0], second.rsplit('-', 1)[0])

    def test_v1_queue_can_upgrade_without_changing_pending_messages(self):
        self.add()
        old_items = self.box.items.copy()
        Path(self.path).write_text(json.dumps({'version': 1, 'node_id': self.box.node_id, 'items': old_items}))
        reloaded = mod.Outbox(self.path, self.box.node_id)
        reloaded.enqueue_sample(41301, 25, 1789400001)
        self.assertEqual(reloaded.items[0], old_items[0])
        self.assertEqual(json.loads(Path(self.path).read_text())['version'], 2)

    def test_uncertain_write_blocks_further_publication(self):
        from unittest.mock import patch
        self.add()
        with patch.object(mod.os, 'rename', side_effect=OSError('storage failure')):
            with self.assertRaises(OSError):
                self.box.enqueue_sample(41301, 25, 1789400001)
        with self.assertRaises(OSError):
            self.box.publish_pending(None)
        with self.assertRaises(OSError):
            self.box.enqueue_sample(41301, 25, 1789400002)
        reloaded = mod.Outbox(self.path, self.box.node_id)
        self.assertEqual(len(reloaded.items), 1)
