from datetime import UTC, datetime, timedelta
from dataclasses import replace
import json

import pytest

from huahai_iot.measurement_admission import admit_measurement, CalibrationState
from huahai_iot.protocol import Quality, SourceType, parse_jsonl_line

NOW = datetime.now(UTC)


def sample():
    return parse_jsonl_line(json.dumps({'code': 41301, 'type': 'json', 'data': {
        'node_id': 'ed1-yangjiang-01', 'timestamp': int(NOW.timestamp()), 'value': 27.5}}) + '\n',
        source_type=SourceType.DEVICE)


def decide(message=None, **kwargs):
    return admit_measurement(message or sample(), now=NOW, **{
        'version': None, 'due_at': None, 'verified': False,
        'allow_uncalibrated': True, **kwargs})


def test_missing_calibration_preserves_fact_and_source():
    original = sample()
    result = decide(original)
    assert result.calibration_state == CalibrationState.MISSING
    assert result.message.quality == Quality.SUSPECT
    assert result.message.source_type == SourceType.DEVICE
    assert result.message.raw_json == original.raw_json
    assert result.message.timestamp == original.timestamp
    assert result.calibration_version is None
    assert result.control_eligible is False


@pytest.mark.parametrize('quality', [Quality.BAD, Quality.MISSING, Quality.SUSPECT])
def test_never_upgrades_poor_quality(quality):
    assert decide(replace(sample(), quality=quality)).message.quality == quality


def test_verified_current_does_not_authorize_control():
    result = decide(version='actual-report-v1', due_at=NOW + timedelta(days=1), verified=True)
    assert result.message.quality == Quality.GOOD
    assert result.calibration_state == CalibrationState.CURRENT
    assert result.calibration_version == 'actual-report-v1'
    assert not result.control_eligible


def test_expired_is_retained_without_valid_calibration_claim():
    result = decide(version='expired-report', due_at=NOW, verified=True)
    assert result.calibration_state == CalibrationState.EXPIRED
    assert result.calibration_version is None
    assert result.message.quality == Quality.SUSPECT


def test_unverified_report_not_treated_as_verified():
    assert decide(version='pending', due_at=NOW + timedelta(days=1)).calibration_state == CalibrationState.UNVERIFIED


def test_strict_mode_unchanged():
    with pytest.raises(ValueError, match='CALIBRATION_REQUIRED'):
        decide(allow_uncalibrated=False)


def test_does_not_relabel_simulation_as_device():
    with pytest.raises(ValueError, match='CALIBRATION_REQUIRED'):
        decide(replace(sample(), source_type=SourceType.TEST_GENERATOR))


def test_naive_expiry_rejected():
    with pytest.raises(ValueError, match='timezone-aware'):
        decide(version='v1', verified=True, due_at=NOW.replace(tzinfo=None))
