"""Source-admission contract, not wired into production until SQL gates exist.

Input must be an authoritative, transactionally locked database snapshot, never
an MQTT payload. Resolving DEVICE does not mark field acceptance complete.
"""
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from .protocol import SourceType


class AdmissionRejected(ValueError):
    pass


@dataclass(frozen=True)
class AdmissionSnapshot:
    policy: str
    node_id: str
    gateway_node_id: str
    identity_status: str
    sync_status: str
    expires_at: datetime
    gateway_status: str
    station_status: str
    organization_status: str
    station_truth: str
    station_source: str
    field_verified: bool
    organization_truth: str
    approval_id: UUID | None = None
    approved_at: datetime | None = None
    revoked_at: datetime | None = None
    credential_version: int = 1
    approved_credential_version: int | None = None


def resolve_source(snapshot: AdmissionSnapshot, *, node_id: str, now: datetime) -> SourceType:
    if not isinstance(snapshot, AdmissionSnapshot):
        raise AdmissionRejected('authoritative snapshot required')
    if now.tzinfo is None or snapshot.expires_at.tzinfo is None:
        raise AdmissionRejected('timezone-aware timestamps required')
    if not node_id or node_id != snapshot.node_id or node_id != snapshot.gateway_node_id:
        raise AdmissionRejected('node binding mismatch')
    if (snapshot.identity_status != 'ACTIVE' or snapshot.sync_status != 'SYNCED'
            or snapshot.gateway_status != 'ACTIVE' or snapshot.station_status != 'ACTIVE'
            or snapshot.organization_status != 'ACTIVE' or snapshot.expires_at <= now
            or snapshot.revoked_at is not None):
        raise AdmissionRejected('identity unavailable')
    if type(snapshot.credential_version) is not int or snapshot.credential_version < 1:
        raise AdmissionRejected('invalid credential version')
    if type(snapshot.field_verified) is not bool:
        raise AdmissionRejected('invalid field acceptance flag')
    if snapshot.policy == 'TEST_ONLY':
        if (snapshot.station_truth != 'TEST_ONLY' or snapshot.station_source != 'TEST_GENERATOR'
                or snapshot.field_verified):
            raise AdmissionRejected('test source mismatch')
        return SourceType.TEST_GENERATOR
    if snapshot.policy != 'DEVICE':
        raise AdmissionRejected('unsupported source policy')
    if (not isinstance(snapshot.approval_id, UUID) or snapshot.approved_at is None
            or snapshot.approved_at.tzinfo is None or snapshot.approved_at > now
            or type(snapshot.approved_credential_version) is not int
            or snapshot.approved_credential_version != snapshot.credential_version):
        raise AdmissionRejected('current credential requires device approval')
    if snapshot.organization_truth not in ('FIELD_UNVERIFIED', 'FIELD_VERIFIED'):
        raise AdmissionRejected('test organization cannot admit field devices')
    expected_truth = 'FIELD_VERIFIED' if snapshot.field_verified else 'FIELD_UNVERIFIED'
    if snapshot.station_truth != expected_truth or snapshot.station_source != 'DEVICE':
        raise AdmissionRejected('field source mismatch')
    return SourceType.DEVICE
