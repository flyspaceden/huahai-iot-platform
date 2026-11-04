from datetime import UTC, datetime, timedelta

from huahai_iot_farm.quality_report_analysis import SamplingAnalysis

START = datetime(2026, 10, 1, tzinfo=UTC)


def reading(minute, semantic, value):
    return {
        'unit_id': 'pond', 'observed_at': START + timedelta(minutes=minute),
        'frozen': {'gateway_id': 'gateway', 'point_id': 'point', 'channel_id': 'channel',
                   'metric_code': 41206, 'unit': 'mg/L', 'source_type': 'DEVICE',
                   'quality': 'GOOD', 'calibration_state': 'VALID', 'interval_seconds': 60,
                   'metric_semantic_hash': semantic, 'value': value},
        'position': {'version': 1, 'position_epoch': 'position-1'},
        'provenance': {'resolution_state': 'RESOLVED'},
    }


def analyze(rows):
    analysis = SamplingAnalysis('Asia/Shanghai', START, START + timedelta(hours=1))
    for row in rows:
        analysis.add(row)
    return analysis.finish()['channels']


def test_ordinary_report_separates_changed_frozen_metric_semantics():
    channels = analyze([reading(0, 'a' * 64, '2'), reading(1, 'b' * 64, '10')])
    assert len(channels) == 2
    assert {row['mean'] for row in channels} == {'2', '10'}
    assert len({row['key'] for row in channels}) == 2
    assert {row['metric_semantic_hash'] for row in channels} == {'a' * 64, 'b' * 64}


def test_unproven_semantics_stay_separate_from_proven_and_keys_do_not_depend_on_order():
    a, b = reading(0, 'a' * 64, '2'), reading(0, None, '10')
    left, right = analyze([a, b]), analyze([b, a])
    def index(rows):
        return {row['metric_semantic_hash']: row['key'] for row in rows}
    assert index(left) == index(right)
    assert len(index(left)) == 2
    assert {row['mean'] for row in left} == {'2', '10'}
