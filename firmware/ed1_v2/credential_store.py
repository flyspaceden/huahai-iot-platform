"""Dedicated signed identity maintenance, separate from app/config/queue state.

Only a physically pinned, approved maintenance package can introduce secrets.
The two-record store is reused in its own private directory. A pending target
survives lost proof/results and reboot; bounded reconnects can use the previous
identity until a signed cloud result durably confirms cutover.
"""

import binascii
import hashlib
import json
import os

from config_store import ConfigStore

SCHEMA = "HH-CREDENTIAL-MIGRATION-v1"
PROOF_SCHEMA = "HH-CREDENTIAL-PROOF-v1"
RESULT_SCHEMA = "HH-CREDENTIAL-RESULT-v1"
PACKAGE_FIELDS = (
    "schema",
    "request_id",
    "node_id",
    "hardware_sha256",
    "control_epoch",
    "sequence",
    "previous_version",
    "previous_sha256",
    "username",
    "client_id",
    "credential_version",
    "credential_sha256",
    "deadline_ms",
    "challenge",
    "supersedes_request_id",
)
PROOF_FIELDS = (
    "schema",
    "request_id",
    "node_id",
    "hardware_sha256",
    "control_epoch",
    "sequence",
    "credential_version",
    "credential_sha256",
    "challenge",
    "boot_id",
    "observed_at_ms",
)
RESULT_FIELDS = ("schema", "request_id", "node_id", "credential_version", "challenge", "status")


class CredentialError(ValueError):
    def __init__(self, reason_code):
        self.reason_code = reason_code


def _fail(reason):
    raise CredentialError(reason)


def device_uid(hardware, *, machine=None, network=None):
    """本机编号的原始字节，按型号取。"""
    if hardware in ("ED1-V1", "ED1-V2"):
        if machine is None:
            import machine
        return machine.unique_id()
    if hardware != "ED2-V1":
        _fail("HARDWARE_UNSUPPORTED")
    # ED2 的 unique_id() 被截断，不同盒子会重复，改用 WiFi 网卡地址。
    try:
        if network is None:
            import network
        wlan = network.WLAN(network.STA_IF)
        if not wlan.active():
            wlan.active(True)
        uid = bytes(wlan.config("mac"))
    except Exception:
        _fail("DEVICE_UID_UNAVAILABLE")
    if len(uid) != 6 or uid == bytes(6):
        _fail("DEVICE_UID_UNAVAILABLE")
    return uid


def _strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                _fail("CREDENTIAL_DUPLICATE_KEY")
            result[key] = value
        return result

    try:
        return json.loads(raw.decode(), object_pairs_hook=pairs)
    except TypeError:
        # Vendor json omits hooks. Packages are flat and signatures cover all
        # parsed identity fields; the private store also checks exact shapes.
        return json.loads(raw.decode())


def _hmac_sha256(key, raw):
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    key += b"\x00" * (64 - len(key))
    inner = bytes(bytearray(value ^ 0x36 for value in key))
    outer = bytes(bytearray(value ^ 0x5C for value in key))
    return hashlib.sha256(outer + hashlib.sha256(inner + raw).digest()).digest()


def _constant_time_equal(left, right):
    if type(left) is not str or type(right) is not str or len(left) != len(right):
        return False
    difference = 0
    for index in range(len(left)):
        difference |= ord(left[index]) ^ ord(right[index])
    return difference == 0


def _sha(raw):
    return binascii.hexlify(hashlib.sha256(raw).digest()).decode()


def _canonical(body, fields):
    return "\n".join(str(body[field]) for field in fields).encode("ascii")


def _sign(body, fields, key):
    return binascii.hexlify(_hmac_sha256(key, _canonical(body, fields))).decode()


def _token(value, maximum=128):
    return (
        type(value) is str
        and 1 <= len(value) <= maximum
        and all("a" <= c <= "z" or "A" <= c <= "Z" or "0" <= c <= "9" or c in "_-" for c in value)
    )


class _PrivateStore(ConfigStore):
    def _write_slot(self, slot, raw):
        self._ensure_directory()
        temporary = self._temporary_paths[slot]
        stale = self._read_path_info(temporary)
        if stale is not None:
            getuid = getattr(os, "geteuid", None)
            if (
                stale[0] & 0o170000 != 0o100000
                or stale[6] > 33000
                or (callable(getuid) and stale[4] != getuid())
            ):
                _fail("CREDENTIAL_TEMPORARY_FILE_UNSAFE")
            # Fixed inactive-slot path only. A completed valid slot is never
            # removed; this repairs real power loss before atomic rename.
            os.remove(temporary)
        chmod, umask = getattr(os, "chmod", None), getattr(os, "umask", None)
        if callable(chmod):
            chmod(self.directory, 0o700)
        previous_mask = umask(0o077) if callable(umask) else None
        try:
            result = ConfigStore._write_slot(self, slot, raw)
            if callable(getattr(os, "sync", None)):
                os.sync()
            if callable(getattr(os, "open", None)) and callable(getattr(os, "fsync", None)):
                directory_fd = os.open(self.directory, os.O_RDONLY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            return result
        finally:
            if previous_mask is not None:
                umask(previous_mask)


class CredentialStore:
    def __init__(self, config, directory, hardware_sha256):
        self.config = config
        self.store = _PrivateStore(directory)
        self.hardware_sha256 = hardware_sha256
        self.key = binascii.unhexlify(config.CONTROL_KEY_HEX)
        self.use_previous = False
        self.selected_pending = False

    def _read(self):
        record = self.store.load()
        if record is None:
            return None
        body = _strict_json(record["payload"])
        if set(body) != {"package", "committed", "previous"} or type(body["committed"]) is not bool:
            _fail("CREDENTIAL_STATE_INVALID")
        self._validate(body["package"])
        return body

    def _validate(self, p):
        if (
            type(p) is not dict
            or set(p) != set(PACKAGE_FIELDS) | {"password", "signature"}
            or p["schema"] != SCHEMA
            or p["node_id"] != self.config.NODE_ID
            or p["hardware_sha256"] != self.hardware_sha256
            or p["control_epoch"] != self.config.CONTROL_EPOCH
        ):
            _fail("CREDENTIAL_TARGET_MISMATCH")
        for field in ("sequence", "previous_version", "credential_version", "deadline_ms", "control_epoch"):
            if type(p[field]) is not int or not 1 <= p[field] <= (1 << 63) - 1:
                _fail("CREDENTIAL_COUNTER_INVALID")
        if (
            p["credential_version"] != p["previous_version"] + 1
            or p["sequence"] != p["credential_version"]
            or not _token(p["username"])
            or not _token(p["client_id"])
            or not _token(p["password"], 43)
            or len(p["password"]) != 43
        ):
            _fail("CREDENTIAL_IDENTITY_INVALID")
        for field in ("previous_sha256", "credential_sha256", "challenge", "hardware_sha256", "signature"):
            if (
                type(p[field]) is not str
                or len(p[field]) != 64
                or any(c not in "0123456789abcdef" for c in p[field])
            ):
                _fail("CREDENTIAL_DIGEST_INVALID")
        if not _constant_time_equal(
            p["credential_sha256"], _sha(p["password"].encode())
        ) or not _constant_time_equal(p["signature"], _sign(p, PACKAGE_FIELDS, self.key)):
            _fail("CREDENTIAL_SIGNATURE_INVALID")

    def _initial(self):
        return dict(
            username=self.config.MQTT_USERNAME,
            client_id=self.config.MQTT_CLIENT_ID,
            password=self.config.MQTT_PASSWORD,
            credential_version=getattr(self.config, "MQTT_CREDENTIAL_VERSION", 1),
        )

    def stage(self, raw, now_ms):
        if type(raw) is not bytes or len(raw) > 4096 or type(now_ms) is not int or now_ms < 1767225600000:
            _fail("CREDENTIAL_PACKAGE_OR_CLOCK_INVALID")
        p = _strict_json(raw)
        self._validate(p)
        current = self._read()
        if current and current["package"] == p:
            return "ALREADY_SAVED"
        superseding = current and not current["committed"]
        if superseding and p["supersedes_request_id"] != current["package"]["request_id"]:
            _fail("CREDENTIAL_MIGRATION_PENDING")
        if now_ms >= p["deadline_ms"]:
            _fail("CREDENTIAL_PACKAGE_EXPIRED")
        previous = (
            current["previous"]
            if superseding
            else self._initial()
            if current is None
            else self._profile(current["package"])
        )
        if previous["credential_version"] != p["previous_version"] or not _constant_time_equal(
            _sha(previous["password"].encode()), p["previous_sha256"]
        ):
            _fail("CREDENTIAL_PREVIOUS_IDENTITY_CHANGED")
        body = dict(package=p, committed=False, previous=previous)
        record = self.store.load()
        seq = 1 if record is None else record["seq"] + 1
        self.store.commit(
            json.dumps(body).encode(),
            p["control_epoch"],
            seq,
            expected_generation=0 if record is None else record["generation"],
        )
        # Explicit read-back; no proof is emitted by this maintenance action.
        if self._read() != body:
            _fail("CREDENTIAL_DURABILITY_FAILED")
        self.use_previous = False
        return "SAVED"

    @staticmethod
    def _profile(p):
        return {field: p[field] for field in ("username", "client_id", "password", "credential_version")}

    def profile(self):
        body = self._read()
        self.selected_pending = body is not None and not body["committed"] and not self.use_previous
        if body is None:
            return self._initial()
        return (
            body["previous"]
            if self.use_previous and not body["committed"]
            else self._profile(body["package"])
        )

    def connect_failed(self):
        body = self._read()
        if body and not body["committed"]:
            self.use_previous = not self.use_previous

    def retry_pending(self):
        body = self._read()
        if body and not body["committed"] and self.use_previous:
            self.use_previous = False
            return True
        return False

    def status(self):
        body = self._read()
        if body is None:
            return {"request_id": None, "committed": False}
        return {
            "request_id": body["package"]["request_id"],
            "credential_version": body["package"]["credential_version"],
            "committed": body["committed"],
        }

    def proof(self, boot_id, observed_at_ms):
        if not self.selected_pending:
            return None
        p = self._read()["package"]
        body = {
            field: p[field] for field in PROOF_FIELDS if field not in ("schema", "boot_id", "observed_at_ms")
        }
        body.update(schema=PROOF_SCHEMA, boot_id=boot_id, observed_at_ms=observed_at_ms)
        body["signature"] = _sign(body, PROOF_FIELDS, self.key)
        return body

    def topic(self, channel):
        p = self._read()["package"]
        if channel not in ("proof", "result"):
            _fail("CREDENTIAL_CHANNEL_INVALID")
        return (
            "huahai/identity/v1/devices/" + p["node_id"] + "/" + str(p["credential_version"]) + "/" + channel
        ).encode()

    def result(self, raw):
        if type(raw) is not bytes or len(raw) > 1024:
            _fail("CREDENTIAL_RESULT_INVALID")
        body = _strict_json(raw)
        state = self._read()
        if state is None or set(body) != set(RESULT_FIELDS) | {"signature"}:
            _fail("CREDENTIAL_RESULT_INVALID")
        p = state["package"]
        if (
            body["schema"] != RESULT_SCHEMA
            or body["status"] not in ("DEVICE_CONFIRMED", "COMMITTED", "COMPLETE")
            or any(
                body[field] != p[field]
                for field in ("request_id", "node_id", "credential_version", "challenge")
            )
            or type(body["signature"]) is not str
            or not _constant_time_equal(body["signature"], _sign(body, RESULT_FIELDS, self.key))
        ):
            _fail("CREDENTIAL_RESULT_NOT_AUTHORIZED")
        if body["status"] == "DEVICE_CONFIRMED" or state["committed"]:
            return body["status"]
        state["committed"] = True
        record = self.store.load()
        self.store.commit(
            json.dumps(state).encode(),
            p["control_epoch"],
            record["seq"] + 1,
            expected_generation=record["generation"],
        )
        self.use_previous = False
        self.selected_pending = False
        return "COMMITTED"
