"""Bounded durable telemetry queue. Transport must authenticate TLS separately.

No hardware imports: test on host before using on the factory firmware.
Power-loss durability depends on the target filesystem's rename/sync semantics.
"""
import json
import os


def identifier(value):
    return (isinstance(value, str) and 1 <= len(value) <= 128
            and all(c in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-'
                    for c in value))


class Outbox:
    def __init__(self, path, node_id, limit=100):
        if not identifier(node_id) or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('invalid node or queue limit')
        self.path, self.node_id, self.limit = path, node_id, limit
        self.items = []
        self.publish_cursor = 0
        try:
            os.stat(path)
        except OSError as error:
            if error.args[0] != 2:
                raise
        else:
            with open(path) as stream:
                raw = stream.read(1048577)
            if len(raw) > 1048576:
                raise ValueError('queue file too large')
            state = json.loads(raw)
            if state.get('node_id') != node_id or state.get('version') != 1:
                raise ValueError('queue identity/version mismatch')
            self.items = state['items']
            if not isinstance(self.items, list) or len(self.items) > limit:
                raise ValueError('invalid queue')
            seen = set()
            for item in self.items:
                self._validate(item)
                if item['message_id'] in seen:
                    raise ValueError('duplicate queued id')
                seen.add(item['message_id'])

    def _validate(self, item):
        if set(item) != {'schema', 'message_id', 'payload'}:
            raise ValueError('invalid envelope')
        if item['schema'] != 'HH-MQTT-v1' or not identifier(item['message_id']):
            raise ValueError('invalid schema/id')
        payload = item['payload']
        if set(payload) != {'code', 'type', 'data'} or payload['type'] != 'json':
            raise ValueError('invalid payload')
        data = payload['data']
        if set(data) != {'node_id', 'timestamp', 'value'} or data['node_id'] != self.node_id:
            raise ValueError('wrong node/data')
        if type(payload['code']) is not int or payload['code'] not in (41301, 41302):
            raise ValueError('unsupported metric')
        if type(data['timestamp']) is not int or not 1704067200 <= data['timestamp'] <= 4102444800:
            raise ValueError('verified Unix seconds required')
        value = data['value']
        low, high = (-40, 80) if payload['code'] == 41301 else (0, 100)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError('invalid measurement')

    def _commit(self, items):
        temporary = self.path + '.tmp'
        with open(temporary, 'w') as stream:
            stream.write(json.dumps({'version': 1, 'node_id': self.node_id, 'items': items}))
            stream.flush()
        if hasattr(os, 'sync'):
            os.sync()
        os.rename(temporary, self.path)
        self.items = items
        if hasattr(os, 'sync'):
            os.sync()

    def enqueue(self, message_id, code, value, unix_seconds, moisture_unit_verified=False):
        if code == 41302 and not moisture_unit_verified:
            raise ValueError('soil moisture VWC unit not verified')
        item = {'schema': 'HH-MQTT-v1', 'message_id': message_id,
                'payload': {'code': code, 'type': 'json', 'data': {
                    'node_id': self.node_id, 'timestamp': unix_seconds, 'value': value}}}
        self._validate(item)
        for old in self.items:
            if old['message_id'] == message_id:
                if old != item:
                    raise ValueError('message id reused with changed data')
                return
        if len(self.items) >= self.limit:
            raise ValueError('outbox full; do not discard unacknowledged observations')
        self._commit(self.items + [item])

    def publish_pending(self, client, limit=4):
        if type(limit) is not int or limit < 1:
            raise ValueError('positive publish limit required')
        topic = ('huahai/v1/devices/' + self.node_id + '/telemetry').encode()
        batch = list(self.items)
        if not batch:
            return
        start = self.publish_cursor % len(batch)
        for offset in range(min(limit, len(batch))):
            item = batch[(start + offset) % len(batch)]
            client.publish(topic, json.dumps(item).encode(), retain=False, qos=1)
            self.publish_cursor = (start + offset + 1) % len(batch)
        # MQTT PUBACK alone must never remove observations.

    def receipt(self, topic, raw):
        expected = ('huahai/v1/devices/' + self.node_id + '/receipts').encode()
        if topic != expected or len(raw) > 4096:
            return False
        try:
            receipt = json.loads(raw)
        except (ValueError, UnicodeError):
            return False
        if not isinstance(receipt, dict) or receipt.get('status') != 'STORED':
            return False
        message_id = receipt.get('message_id')
        remaining = [item for item in self.items if item['message_id'] != message_id]
        if len(remaining) == len(self.items):
            return False
        self._commit(remaining)
        return True
