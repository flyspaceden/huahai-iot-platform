"""Pure Stage B transport preparation; never writes files or opens a listener.

Changing TLS transport does not authorize DEVICE data or change TEST_ONLY policy.
Deployment must compare original bytes immediately before atomic replacement and
retain them for rollback. These helpers do not provide that deployment operation.
"""

from __future__ import annotations

import re

HOSTNAME = "iot-admin.huahainongke.com"
PRIVATE_IP = "172.17.228.115"
PORT = "8883"
TRUST = "/etc/ssl/certs/ca-certificates.crt"
HOST_ENTRY = f"{PRIVATE_IP}\t{HOSTNAME}\t# huahai-mqtt-stage-b\n".encode()
OLD_TRANSPORT = {
    "HUAI_MQTT_HOST": "localhost",
    "HUAI_MQTT_PORT": "18883",
    "HUAI_MQTT_CA_FILE": "/etc/huahai-mqtt/TEST_ONLY-ca.crt",
}
NEW_TRANSPORT = dict(zip(OLD_TRANSPORT, (HOSTNAME, PORT, TRUST), strict=True))


def prepare_hosts(original: bytes) -> bytes:
    """Append one alias, or accept our exact dedicated line; reject conflicts."""
    if not isinstance(original, bytes) or len(original) > 1024 * 1024:
        raise ValueError("INVALID_HOSTS_INPUT")
    text = original.decode("utf-8")
    if "\x00" in text:
        raise ValueError("INVALID_HOSTS_INPUT")
    matches = []
    for line in text.splitlines():
        fields = line.split("#", 1)[0].split()
        if len(fields) > 1 and any(x.lower().rstrip(".") == HOSTNAME for x in fields[1:]):
            matches.append(fields)
    if matches:
        # Reject duplicate aliases even on the same line. Never overwrite an
        # existing public, loopback or IPv6 mapping to force TLS to work.
        if (
            len(matches) != 1
            or HOST_ENTRY not in original.splitlines(keepends=True)
            or matches[0][0] != PRIVATE_IP
            or sum(x.lower().rstrip(".") == HOSTNAME for x in matches[0][1:]) != 1
        ):
            raise ValueError("HOSTNAME_MAPPING_CONFLICT")
        return original
    return original + (b"\n" if original and not original.endswith(b"\n") else b"") + HOST_ENTRY


def prepare_service_environment(original: bytes) -> bytes:
    """Replace exactly three verified test-TLS settings, preserving all others.

    No shell evaluation, no secret values emitted, no production/source switch.
    Only the simple unquoted transport lines emitted by Step 1 are accepted.
    """
    if not isinstance(original, bytes) or len(original) > 65536:
        raise ValueError("INVALID_ENVIRONMENT_INPUT")
    text = original.decode("utf-8")
    if "\x00" in text or "\r" in text:
        raise ValueError("INVALID_ENVIRONMENT_INPUT")
    lines = text.splitlines(keepends=True)
    found = {}
    for index, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Step 1 emits only single-line assignments, with one quoted DSN.
        # Reject continuations/multiline quotes instead of treating a line inside
        # an unrelated value as an actual MQTT assignment (systemd syntax).
        match = re.fullmatch(r"""([A-Za-z_][A-Za-z_0-9]*)=(?:[^'"\\]*|"[^"\\]*"|'[^'\\]*')""", stripped)
        if not match:
            raise ValueError("UNSUPPORTED_ENVIRONMENT_SYNTAX")
        if match[1] in OLD_TRANSPORT:
            key = match[1]
            if key in found or stripped != f"{key}={OLD_TRANSPORT[key]}":
                raise ValueError("TRANSPORT_CONFIGURATION_DRIFT")
            found[key] = index
    if set(found) != set(OLD_TRANSPORT):
        raise ValueError("TRANSPORT_CONFIGURATION_INCOMPLETE")
    for key, index in found.items():
        ending = "\n" if lines[index].endswith("\n") else ""
        lines[index] = f"{key}={NEW_TRANSPORT[key]}{ending}"
    return "".join(lines).encode()
