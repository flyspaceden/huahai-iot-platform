"""Bounded per-device ACL expansion; never rotates a working MQTT password."""

from uuid import UUID

from .mqtt_identity import device_acls


def _normalize(acls):
    return {(x["acltype"], x["topic"], x["allow"], x.get("priority", 0)) for x in acls}


def enable_device_control(
    broker, *, gateway_id, node_id, username, client_id, credential_version, apply=False
):
    identifier = UUID(str(gateway_id))
    if type(credential_version) is not int or credential_version < 1:
        raise ValueError("invalid credential version")
    role = "hh-device-" + identifier.hex + "-v" + str(credential_version)
    before = device_acls(node_id)
    desired = device_acls(node_id, control_enabled=True)
    client = broker.request("getClient", username=username)["data"]["client"]
    if (
        client.get("clientid") != client_id
        or client.get("groups", [])
        or client.get("disabled") is not False
        or [r["rolename"] for r in client.get("roles", [])] != [role]
    ):
        raise ValueError("MQTT client ownership mismatch")
    current = broker.request("getRole", rolename=role)["data"]["role"]["acls"]
    if _normalize(current) == _normalize(desired):
        return {"status": "ALREADY_ENABLED", "node_id": node_id, "credential_unchanged": True}
    original = _normalize(current)
    if not _normalize(before) <= original <= _normalize(desired):
        raise ValueError("unexpected role ACL drift")
    if not apply:
        return {"status": "READY_NOT_APPLIED", "node_id": node_id, "credential_unchanged": True}
    try:
        for acl in desired[len(before) :]:
            if _normalize([acl]) <= original:
                continue
            broker.request("addRoleACL", rolename=role, **acl)
        actual = broker.request("getRole", rolename=role)["data"]["role"]["acls"]
        if _normalize(actual) != _normalize(desired):
            raise ValueError("control ACL verification failed")
    except Exception:
        # An add can succeed remotely but lose its response. Re-read before
        # rollback and remove only this operation's newly observed exact ACLs.
        # If the broker remains unavailable, a rerun reconciles a known subset
        # without changing the password or accepting any unrelated ACL drift.
        actual = broker.request("getRole", rolename=role)["data"]["role"]["acls"]
        added = _normalize(actual) - original
        for acl in reversed(desired[len(before) :]):
            if _normalize([acl]) <= added:
                broker.request("removeRoleACL", rolename=role, acltype=acl["acltype"], topic=acl["topic"])
        raise
    return {"status": "ENABLED", "node_id": node_id, "credential_unchanged": True}
