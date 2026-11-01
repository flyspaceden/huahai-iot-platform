from datetime import UTC, datetime
from uuid import uuid4

import pytest
from test_quality_report_fact_boundaries import FactsTx, report
from test_quality_report_lab import document

from huahai_iot_farm import quality_report_facts as facts


@pytest.mark.parametrize(('day', 'at', 'outcome', 'state', 'available'), [
    ('2026-10-27', None, 'PASS', 'DECLARED_DATE', 1),
    ('2026-10-28', None, 'INSUFFICIENT', 'CUTOFF_UNCERTAIN', 0),
    ('2026-10-29', None, 'INSUFFICIENT', 'FUTURE_REFERENCE', 0),
    (None, '2026-10-28T12:00:00+08:00', 'PASS', 'DECLARED_DATE', 1),
    (None, '2026-10-28T12:00:01+08:00', 'INSUFFICIENT', 'FUTURE_REFERENCE', 0),
])
def test_batch_sample_cutoff_requires_proven_time(tmp_path, day, at, outcome, state, available):
    batch = report('BATCH')
    batch['time_to'] = datetime(2026, 10, 28, 3, tzinfo=UTC)
    doc = document(value='1', batch='batch', at=at)
    doc['payload']['sample']['sample_date'] = day
    doc['payload']['unit_ids'] = ['pond']
    doc.update(asset_id='asset', sha256='a' * 64, byte_size=10, content_type='application/pdf')
    result = facts.extract(FactsTx(batch, [doc]), batch,
        {'job_id': uuid4(), 'lease_token': uuid4(), 'data_cutoff_at': datetime(2026, 10, 28, 4, tzinfo=UTC)},
        tmp_path)['summary']['lab']
    assert result['documents_count'] == 1
    assert result['results'][0]['sample_outcome'] == outcome
    assert result['results'][0]['outcome'] == outcome
    assert result['results'][0]['sample_time_state'] == state
    assert result['available_results'] == available


def test_cutoff_uncertain_sample_is_visible_in_synthetic_formal_pdf(tmp_path):
    from pypdf import PdfReader
    from test_quality_report_pdf import sample_payload

    from huahai_iot_farm.quality_report_pdf import render_report

    batch = report('BATCH')
    batch['time_to'] = datetime(2026, 10, 28, 3, tzinfo=UTC)
    doc = document(value='1', batch='batch', at=None)
    doc['payload']['sample']['sample_date'] = '2026-10-28'
    doc['payload']['unit_ids'] = ['pond']
    doc.update(asset_id='asset', sha256='a' * 64, byte_size=10, content_type='application/pdf')
    snapshot = facts.extract(FactsTx(batch, [doc]), batch,
        {'job_id': uuid4(), 'lease_token': uuid4(), 'data_cutoff_at': datetime(2026, 10, 28, 4, tzinfo=UTC)},
        tmp_path)
    payload = sample_payload()
    payload['summary'] = snapshot['summary']
    payload['evidence'] = snapshot['evidence']
    payload['date_from'] = payload['date_to'] = '2026-10-28'
    payload['time_from'] = batch['time_from'].isoformat()
    payload['time_to'] = batch['time_to'].isoformat()
    payload['data_cutoff_at'] = '2026-10-28T04:00:00Z'
    payload['scope'].update(unit_ids=['pond'], batch_code='合成批次')
    payload['narrative'] = {'state': 'UNAVAILABLE', 'items': [], 'reason': '未调用模型'}
    payload['title'] = '合成批次报告，仅本地验收'
    target = tmp_path / 'synthetic-cutoff-report.pdf'
    render_report(payload, target)
    contents = ''.join(page.extract_text() or '' for page in PdfReader(target).pages).replace('\n', '')
    assert '合成检测资料' in contents
    assert '采样仅有截止当天日期' in contents
    assert '不能确认截止前已发生' in contents


def test_unrelated_future_sample_does_not_mark_pond_report_as_future(tmp_path):
    pond = report()
    doc = document(value='1', at='2027-01-01T00:00:00+08:00')
    doc['payload']['unit_ids'] = ['pond']
    doc.update(asset_id='asset', sha256='a' * 64, byte_size=10, content_type='application/pdf')
    summary = facts.extract(FactsTx(pond, [doc]), pond,
        {'job_id': uuid4(), 'lease_token': uuid4(), 'data_cutoff_at': datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path)['summary']
    assert summary['lab']['documents_count'] == 0
    assert 'FUTURE_SAMPLE_DATE' not in {issue['code'] for issue in summary['issues']}


def test_cutoff_isolated_per_sample_in_same_original(tmp_path):
    from test_quality_report_lab_samples import multi

    batch = report('BATCH')
    batch['time_to'] = datetime(2026, 10, 28, 3, tzinfo=UTC)
    doc = multi()
    for sample in doc['payload']['samples']:
        sample.update(unit_id=None, unit_ids=['pond'], batch_id='batch')
        sample['sample'].update(
            sampled_at=None, sample_date='2026-10-28' if sample['sample_id'] == 'a' else '2026-10-27'
        )
    doc.update(asset_id='asset', sha256='a' * 64, byte_size=10, content_type='application/pdf')
    summary = facts.extract(FactsTx(batch, [doc]), batch,
        {'job_id': uuid4(), 'lease_token': uuid4(), 'data_cutoff_at': datetime(2026, 10, 28, 4, tzinfo=UTC)},
        tmp_path)['summary']
    lab = summary['lab']
    values = {row['sample_id']: row for row in lab['results']}
    assert lab['documents_count'] == 1 and lab['available_results'] == 1
    assert values['a']['sample_outcome'] == 'INSUFFICIENT'
    assert values['b']['sample_outcome'] == 'FAIL'
    assert 'SAMPLE_DATE_CUTOFF_UNCERTAIN' in {issue['code'] for issue in summary['issues']}
