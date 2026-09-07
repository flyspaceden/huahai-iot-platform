# MQTT Broker local acceptance

This configuration is local-only, not a deployment or authorization to expose 8883.
Run `.venv/bin/python scripts/test_mqtt_broker.py` with Docker Desktop and the
project's pinned paho-mqtt 2.1.0 dependency. It creates an isolated temporary CA,
random test-only credentials, a unique container and an ephemeral loopback port.
It removes its own container and temporary files in `finally`. Credentials are
never printed or placed in process arguments.

Pinned official image: `eclipse-mosquitto:2.0.22@sha256:212f89e1eaeb2c322d6441b64396e3346026674db8fa9c27beac293405c32b3c`.
The Docker official manifest was verified on 2026-09-06. Mosquitto's website lists
2.1.2 but that exact official Docker tag returned manifest-not-found, so this
tested 2.0.22 image is intentional; do not claim latest or automatically upgrade.

Sources:
- https://hub.docker.com/_/eclipse-mosquitto
- https://mosquitto.org/documentation/dynamic-security/
- https://mosquitto.org/man/mosquitto-conf-5.html

Dynamic Security binds username/password/clientid triples. Default send, receive,
subscribe and unsubscribe access are explicitly denied. Each device gets exact
telemetry/status publish and receipts subscribe/receive ACLs; no wildcard device
permission. A separate provisioning identity alone controls `$CONTROL`; adapter
credentials must never get that role. `disableClient` must disconnect an existing
client as well as deny reconnection. File reload alone is not revocation proof.

MQTT v5 negative tests check explicit PUBACK 0x87 and SUBACK 0x87. A missing received
message is never used alone as evidence. MQTT 3.1.1 cannot express negative PUBACK:
its receiver-side absence needs broker deny logs/other positive evidence. The
suite additionally checks MQTT 3.1.1 positive bidirectional delivery, negative
SUBACK 0x80, a newly emitted Broker `Denied PUBLISH` log for unauthorized publish,
Client-ID impersonation without victim disconnect, and revoke old/new sessions.
ED1 actual firmware compatibility remains a separate gate.
retain is globally disabled for this pilot, including status; no retained online
message can masquerade as live state. Broker quotas are only coarse bounds;
per-device 60/minute and credential expiry also require the application/provisioner.
No production credentials, automatic expiry synchronizer, cloud listener, ED1
firmware validation, PG/TDengine acceptance or UI acceptance is implied here.
