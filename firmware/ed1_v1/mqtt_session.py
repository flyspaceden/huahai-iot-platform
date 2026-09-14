"""Cooperative reconnect loop; inject a firmware-verified TLS client factory.

The client factory must enforce CA AND hostname verification and bounded
socket timeouts. No unsafe universal umqtt TLS configuration is guessed here.
"""


class Session:
    def __init__(self, outbox, factory, tls_verified=False):
        if not tls_verified:
            raise ValueError('verified TLS transport required')
        self.outbox, self.factory = outbox, factory
        self.client = None
        self.retry_at = 0
        self.delay = 1
        self.publish_at = 0
        self.ping_at = 0

    def step(self, seconds):
        """seconds: monotonic elapsed seconds supplied by caller, not wall time."""
        if seconds < self.retry_at:
            return 'BACKOFF'
        try:
            if self.client is None:
                self.client = self.factory()
                self.client.set_callback(self.outbox.receipt)
                self.client.connect()
                self.client.subscribe(('huahai/v1/devices/' + self.outbox.node_id + '/receipts').encode(), qos=1)
                self.publish_at = seconds
                self.ping_at = seconds + 20
            self.client.check_msg()
            if seconds >= self.publish_at:
                self.outbox.publish_pending(self.client)
                self.publish_at = seconds + 30
            if seconds >= self.ping_at:
                self.client.ping()
                self.ping_at = seconds + 20
            self.delay = 1
            return 'CONNECTED'
        except OSError:
            client, self.client = self.client, None
            if client is not None:
                try:
                    client.disconnect()
                except Exception:
                    pass
            self.retry_at = seconds + self.delay
            self.delay = min(60, self.delay * 2)
            return 'RETRY'
