from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest

from huahai_iot.mqtt_admission import AdmissionRejected, AdmissionSnapshot, resolve_source
from huahai_iot.protocol import SourceType

NOW = datetime(2026, 9, 14, tzinfo=UTC)
TEST = AdmissionSnapshot('TEST_ONLY', 'node', 'node', 'ACTIVE', 'SYNCED',
    NOW + timedelta(days=1), 'ACTIVE', 'ACTIVE', 'ACTIVE', 'TEST_ONLY',
    'TEST_GENERATOR', False, 'TEST_ONLY')
DEVICE = replace(TEST, policy='DEVICE', station_truth='FIELD_UNVERIFIED',
    station_source='DEVICE', organization_truth='FIELD_UNVERIFIED',
    approval_id=UUID(int=1), approved_at=NOW, approved_credential_version=1)


def test_test_source_stays_test():
    assert resolve_source(TEST, node_id='node', now=NOW) == SourceType.TEST_GENERATOR


def test_field_data_is_not_field_acceptance():
    assert resolve_source(DEVICE, node_id='node', now=NOW) == SourceType.DEVICE
    assert DEVICE.field_verified is False
    verified = replace(DEVICE, station_truth='FIELD_VERIFIED', field_verified=True)
    assert resolve_source(verified, node_id='node', now=NOW) == SourceType.DEVICE


@pytest.mark.parametrize('changes', [
    {'identity_status': 'REVOKED'}, {'sync_status': 'PENDING'},
    {'gateway_status': 'PENDING'}, {'station_status': 'INACTIVE'},
    {'organization_status': 'INACTIVE'}, {'expires_at': NOW},
    {'gateway_node_id': 'other'}, {'revoked_at': NOW},
    {'policy': 'OTHER'}, {'field_verified': 1}, {'credential_version': True},
    {'expires_at': NOW.replace(tzinfo=None)},
])
@pytest.mark.parametrize('snapshot', [TEST, DEVICE])
def test_reject_invalid_snapshot(snapshot, changes):
    with pytest.raises(AdmissionRejected):
        resolve_source(replace(snapshot, **changes), node_id='node', now=NOW)


@pytest.mark.parametrize('changes', [
    {'station_source': 'TEST_GENERATOR'}, {'station_truth': 'TEST_ONLY'},
    {'organization_truth': 'TEST_ONLY'}, {'approval_id': None},
    {'approved_at': None}, {'approved_at': NOW + timedelta(seconds=1)},
    {'approved_credential_version': 2}, {'approved_credential_version': True},
    {'field_verified': True}, {'station_truth': 'FIELD_VERIFIED'},
])
def test_cannot_promote_test_or_unapproved_identity(changes):
    with pytest.raises(AdmissionRejected):
        resolve_source(replace(DEVICE, **changes), node_id='node', now=NOW)


def test_payload_is_not_an_authoritative_identity():
    with pytest.raises(AdmissionRejected):
        resolve_source({'source_type': 'DEVICE'}, node_id='node', now=NOW)
