"""Bounded, signed network switch commands; never log a Wi-Fi password."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from uuid import UUID

from .config_control import sign_control_envelope

SCHEMA = "HH-NETWORK-DESIRED-v1"
RESULT_SCHEMA = "HH-NETWORK-RESULT-v1"
RESULT_FIELDS = frozenset(
    (
        "schema",
        "node",
        "epoch",
        "nonce",
        "boot_id",
        "request_id",
        "seq",
        "payload_sha256",
        "mode",
        "status",
        "signature",
    )
)


def canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode("ascii")


def validate_profile(mode, ssid, password):
    if mode not in ("WIFI", "LTE") or type(ssid) is not str or type(password) is not str:
        raise ValueError("NETWORK_PROFILE_INVALID")
    if any(ord(c) < 32 or ord(c) == 127 for c in ssid + password):
        raise ValueError("NETWORK_PROFILE_INVALID")
    if mode == "WIFI":
        if not 1 <= len(ssid.encode("utf-8")) <= 32 or not 8 <= len(password.encode("utf-8")) <= 63:
            raise ValueError("NETWORK_WIFI_INVALID")
    elif ssid or password:
        raise ValueError("NETWORK_LTE_INVALID")


def make_offer(job, key):
    validate_profile(job["mode"], job["ssid"], job["password"])
    payload = canonical(
        {
            "request_id": job["request_id"],
            "mode": job["mode"],
            "ssid": job["ssid"],
            "password": job["password"],
            "expires_at_ms": job["expires_at_ms"],
        }
    )
    envelope = sign_control_envelope(
        node=job["node"],
        epoch=job["epoch"],
        nonce=job["nonce"],
        seq=job["seq"],
        kind="NETWORK_CHANGE",
        payload=payload,
        control_key=key,
    )
    return canonical(
        {"schema": SCHEMA, "envelope": envelope.to_mapping(), "payload": payload.decode("ascii")}
    ), hashlib.sha256(payload).hexdigest()


def parse_result(raw, key, job):
    def pairs(items):
        value = {}
        for k, v in items:
            if k in value:
                raise ValueError("NETWORK_RESULT_INVALID")
            value[k] = v
        return value

    if type(raw) is not bytes or not 1 <= len(raw) <= 2048:
        raise ValueError("NETWORK_RESULT_INVALID")
    try:
        body = json.loads(raw.decode("ascii"), object_pairs_hook=pairs)
        if set(body) != RESULT_FIELDS or body["schema"] != RESULT_SCHEMA:
            raise ValueError
        for field in ("epoch", "seq"):
            if type(body[field]) is not int or body[field] != job[field]:
                raise ValueError
        for field in ("node", "request_id", "payload_sha256"):
            if body[field] != job[field]:
                raise ValueError
        if body["status"] not in ("APPLIED", "ROLLED_BACK") or body["mode"] not in ("WIFI", "LTE"):
            raise ValueError
        if body["status"] == "APPLIED" and body["mode"] != job["mode"]:
            raise ValueError
        for field in ("nonce", "boot_id"):
            if type(body[field]) is not str or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", body[field]
            ):
                raise ValueError
        signature = body.pop("signature")
        if type(signature) is not str or not hmac.compare_digest(
            signature, hmac.new(key, canonical(body), hashlib.sha256).hexdigest()
        ):
            raise ValueError
        return body
    except (ValueError, KeyError, TypeError, UnicodeError) as error:
        raise ValueError("NETWORK_RESULT_INVALID") from error


class NetworkControlService:
    def __init__(self, repository, key_vault, publisher):
        self.repository, self.key_vault, self.publisher = repository, key_vault, publisher

    def dispatch_one(self):
        from .config_dispatch import _publisher_succeeded, control_topic

        try:
            job = self.repository.claim()
            if job is None:
                return False
            raw, digest = make_offer(job, self.key_vault.get_control_key(job["node"]))
            if self.repository.mark(job["request_id"], job["seq"], digest) is not True:
                return False
            # Publication is uncertain; keep the durable request pending its
            # device proof/expiry, never mark it applied or blindly reissue.
            return _publisher_succeeded(
                self.publisher.publish(control_topic(job["node"], "desired"), raw, qos=1, retain=False)
            )
        except Exception:
            return False

    def handle_result(self, topic, raw):
        from .config_dispatch import control_topic

        if type(raw) is not bytes or len(raw) > 2048:
            raise ValueError("NETWORK_RESULT_INVALID")
        try:
            node = topic.split("/")[-2]
            request = str(UUID(json.loads(raw)["request_id"]))
        except (ValueError, TypeError, KeyError, IndexError) as error:
            raise ValueError("NETWORK_RESULT_INVALID") from error
        if topic != control_topic(node, "diagnostic"):
            raise ValueError("NETWORK_RESULT_INVALID")
        job = self.repository.for_result(request, node)
        if not job:
            raise ValueError("NETWORK_RESULT_UNSOLICITED")
        body = parse_result(raw, self.key_vault.get_control_key(node), job)
        if self.repository.record(body) is not True:
            return False
        receipt = {k: body[k] for k in ("node", "epoch", "nonce", "request_id", "payload_sha256", "status")}
        receipt["schema"] = "HH-NETWORK-CONFIRMED-v1"
        receipt["signature"] = hmac.new(
            self.key_vault.get_control_key(node), canonical(receipt), hashlib.sha256
        ).hexdigest()
        self.publisher.publish(control_topic(node, "desired"), canonical(receipt), qos=1, retain=False)
        return True
