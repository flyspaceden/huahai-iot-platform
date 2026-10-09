# ruff: noqa: SIM105, B905 -- MicroPython lacks contextlib and zip(strict=).
"""Durable trial/rollback of one private network profile; no identity changes."""

import binascii
import hashlib
import json
import os

from config_store import ConfigStore


def _bytes(value):
    return json.dumps(value).encode("utf-8")


def _hash(raw):
    return binascii.hexlify(hashlib.sha256(raw).digest()).decode()


class NetworkSettings:
    def __init__(self, directory, default):
        self.store = ConfigStore(directory)
        self.default = default
        record = self.store.load()
        self.state = (
            {"active": default, "pending": None, "result": None}
            if record is None
            else json.loads(record["payload"])
        )
        self.deadline = None
        self.trial = False
        self.rollback_pending = self.state["pending"] is not None
        if self.rollback_pending:
            try:
                self.finish(False)
            except Exception:
                pass

    def _save(self, value):
        # Ensure parents without ever touching device credentials, config or queues.
        parent = ""
        for part in self.store.directory.split("/"):
            if not part:
                continue
            parent += "/" + part
            try:
                os.mkdir(parent)
            except OSError:
                pass
        record = self.store.load()
        chmod = getattr(os, "chmod", None)
        if callable(chmod):
            chmod(self.store.directory, 0o700)
        self.store.commit(_bytes(value), 1, 1 if record is None else record["seq"] + 1)
        check = self.store.load()
        if check is None or json.loads(check["payload"]) != value:
            raise ValueError("NETWORK_STORE_UNCONFIRMED")
        self.state = value

    def profile(self):
        return (
            self.state["pending"]["profile"]
            if self.trial and self.state["pending"] is not None
            else self.state["active"]
        )

    def stage(self, envelope, raw, now, unix_ms, ticks_add):
        body = json.loads(raw)
        if set(body) != {"request_id", "mode", "ssid", "password", "expires_at_ms"}:
            raise ValueError("NETWORK_REQUEST_INVALID")
        mode, ssid, password = body["mode"], body["ssid"], body["password"]
        if type(ssid) is not str or type(password) is not str or mode not in ("WIFI", "LTE"):
            raise ValueError("NETWORK_PROFILE_INVALID")
        if mode == "WIFI" and (not 1 <= len(ssid.encode()) <= 32 or not 8 <= len(password.encode()) <= 63):
            raise ValueError("NETWORK_WIFI_INVALID")
        if mode == "LTE" and (ssid or password):
            raise ValueError("NETWORK_LTE_INVALID")
        if type(body["expires_at_ms"]) is not int or not unix_ms < body["expires_at_ms"] <= unix_ms + 300000:
            raise ValueError("NETWORK_REQUEST_EXPIRED")
        if self.state["pending"] is not None or self.state["result"] is not None:
            raise ValueError("NETWORK_CHANGE_BUSY")
        if type(body["request_id"]) is not str or len(body["request_id"]) != 36:
            raise ValueError("NETWORK_REQUEST_INVALID")
        trial = {
            "profile": {"mode": mode, "ssid": ssid, "password": password},
            "request_id": body["request_id"],
            "seq": envelope.seq,
            "epoch": envelope.epoch,
            "payload_sha256": _hash(raw),
        }
        self._save({"active": self.state["active"], "pending": trial, "result": None})
        self.deadline = ticks_add(now, min(90000, body["expires_at_ms"] - unix_ms))
        self.trial = True
        self.rollback_pending = False

    def finish(self, applied):
        pending = self.state["pending"]
        if pending is None:
            return
        if not applied:
            self.trial = False
            self.rollback_pending = True
        active = pending["profile"] if applied else self.state["active"]
        result = {k: pending[k] for k in ("request_id", "epoch", "seq", "payload_sha256")}
        result.update(mode=active["mode"], status="APPLIED" if applied else "ROLLED_BACK")
        self._save({"active": active, "pending": None, "result": result})
        self.deadline = None
        self.trial = False
        self.rollback_pending = False

    def clear_result(self):
        self._save({"active": self.state["active"], "pending": self.state["pending"], "result": None})

    def confirm(self, raw, node, nonce, key):
        from control_runtime import _hmac_sha256

        body = json.loads(raw)
        if set(body) != {
            "schema",
            "node",
            "epoch",
            "nonce",
            "request_id",
            "payload_sha256",
            "status",
            "signature",
        }:
            raise ValueError("NETWORK_CONFIRMATION_INVALID")
        result = self.state["result"]
        if result is None:
            return
        if body["schema"] != "HH-NETWORK-CONFIRMED-v1" or body["node"] != node or body["nonce"] != nonce:
            raise ValueError("NETWORK_CONFIRMATION_INVALID")
        for field in ("epoch", "request_id", "payload_sha256", "status"):
            if body[field] != result[field]:
                raise ValueError("NETWORK_CONFIRMATION_INVALID")
        signature = body.pop("signature")
        canonical = (
            "{" + ",".join(json.dumps(k) + ":" + json.dumps(body[k]) for k in sorted(body)) + "}"
        ).encode("ascii")
        expected = binascii.hexlify(_hmac_sha256(key, canonical)).decode()
        if type(signature) is not str or len(signature) != 64:
            raise ValueError("NETWORK_CONFIRMATION_INVALID")
        diff = 0
        for a, b in zip(signature, expected):
            diff |= ord(a) ^ ord(b)
        if diff:
            raise ValueError("NETWORK_CONFIRMATION_INVALID")
        self.clear_result()

    def result(self, node, nonce, boot_id, key):
        result = self.state["result"]
        if result is None:
            return None
        # Use the same reviewed MicroPython HMAC primitive as control envelopes.
        from control_runtime import _hmac_sha256

        body = dict(result, schema="HH-NETWORK-RESULT-v1", node=node, nonce=nonce, boot_id=boot_id)
        raw = ("{" + ",".join(json.dumps(k) + ":" + json.dumps(body[k]) for k in sorted(body)) + "}").encode(
            "ascii"
        )
        body["signature"] = binascii.hexlify(_hmac_sha256(key, raw)).decode()
        return _bytes(body)
