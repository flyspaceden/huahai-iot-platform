from copy import deepcopy
from uuid import uuid4

import pytest

from huahai_iot_farm.quality_report_analysis import compare_lab
from huahai_iot_farm.quality_report_models import StandardSave


def standard(**changes):
    value = StandardSave(
        client_command_id=uuid4(), title='仅用于本地测试的合成标准',
        number='合成编号', version_label='合成第1版',
        category='PRODUCT', effective_from='2020-01-01', status='VERIFIED', reason='本地合成测试',
        clauses=[{'name': '合成项目', 'matrix': '鱼体', 'species_name': '合成鱼', 'analyte_form': '合成形态',
                  'unit': 'mg/kg', 'method': '合成方法', 'upper': '5', 'page': 2, 'verified': True}],
    ).model_dump(mode='json')
    value.update(standard_id='synthetic-standard', version=1, **changes)
    return value


def result(value='1'):
    return {'name': '合成项目', 'analyte_form': '合成形态', 'unit': 'mg/kg', 'method': '合成方法',
            'qualifier': 'VALUE', 'value': value, 'raw_result': value, 'lod': '0', 'loq': '0'}


SAMPLE = {'sample_matrix': '鱼体', 'species_name': '合成鱼'}


@pytest.mark.parametrize(('source', 'value', 'reference'), [
    ({}, '1', 'WITHIN_REFERENCE'),
    ({}, '10', 'OUTSIDE_REFERENCE'),
    ({'official_url': 'https://example.invalid/claim'}, '1', 'WITHIN_REFERENCE'),
    ({'asset_id': str(uuid4())}, '1', 'WITHIN_REFERENCE'),
    ({'official_url': 'https://openstd.samr.gov.cn.evil.example/x'}, '1', 'WITHIN_REFERENCE'),
])
def test_missing_or_unproven_source_is_reference_only(source, value, reference):
    measured = result(value)
    output = compare_lab(measured, SAMPLE, [standard(**source)], '2026-10-01')
    assert output['outcome'] == 'INSUFFICIENT'
    assert '标准依据不完整' in output['reason']
    assert output['comparisons'][0]['outcome'] == 'INSUFFICIENT'
    assert output['comparisons'][0]['reference_outcome'] == reference
    assert '参考' in output['comparisons'][0]['reason']
    assert measured == result(value)


def test_missing_page_stays_reference_even_on_official_domain():
    data = standard(official_url='https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=SYNTHETIC')
    data['clauses'][0]['page'] = None
    output = compare_lab(result(), SAMPLE, [data], '2026-10-01')
    assert output['outcome'] == 'INSUFFICIENT'
    assert output['comparisons'][0]['reference_outcome'] == 'WITHIN_REFERENCE'


def test_manually_verified_source_and_clause_keep_numeric_judgment():
    data = standard(official_url='https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=SYNTHETIC')
    original = deepcopy(data)
    assert compare_lab(result('1'), SAMPLE, [data], '2026-10-01')['outcome'] == 'PASS'
    assert compare_lab(result('10'), SAMPLE, [data], '2026-10-01')['outcome'] == 'FAIL'
    assert data == original


def test_company_archival_entry_is_never_used_for_product_conformance():
    data = standard(category='COMPANY', official_url='https://openstd.samr.gov.cn/x')
    assert compare_lab(result(), SAMPLE, [data], '2026-10-01')['outcome'] == 'INSUFFICIENT'


@pytest.mark.parametrize('url', [
    'http://openstd.samr.gov.cn/source',
    'https://openstd.samr.gov.cn@evil.example/source',
    'https://openstd.samr.gov.cn:444/source',
    'https://openstd.samr.gov.cn/',
    'https://openstd.samr.gov.cn/source#unverified',
])
def test_untrusted_url_cannot_be_a_verified_source(url):
    output = compare_lab(result(), SAMPLE, [standard(official_url=url)], '2026-10-01')
    assert output['outcome'] == 'INSUFFICIENT'
    assert output['comparisons'][0]['reference_outcome'] == 'WITHIN_REFERENCE'


@pytest.mark.parametrize('change', ['draft', 'unverified_clause', 'missing_version', 'missing_effective'])
def test_reference_remains_reference_when_approval_or_version_is_missing(change):
    data = standard(official_url='https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=SYNTHETIC')
    if change == 'draft':
        data['status'] = 'DRAFT'
    elif change == 'unverified_clause':
        data['clauses'][0]['verified'] = False
    elif change == 'missing_version':
        data['version_label'] = ''
    else:
        data['effective_from'] = None
    output = compare_lab(result(), SAMPLE, [data], '2026-10-01')
    assert output['outcome'] == 'INSUFFICIENT'
    assert output['comparisons'][0]['reference_outcome'] == 'WITHIN_REFERENCE'


def test_latest_draft_does_not_replace_applicable_verified_version():
    old = standard(official_url='https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=SYNTHETIC')
    new = deepcopy(old)
    new.update(version=2, status='DRAFT')
    output = compare_lab(result(), SAMPLE, [old, new], '2026-10-01')
    assert output['outcome'] == 'PASS'
    assert output['comparisons'][0]['standard_version'] == 1


def test_manually_verified_source_is_not_restricted_to_fixed_domain():
    data = standard(official_url='https://publisher.example.org/standard-synthetic')
    output = compare_lab(result(), SAMPLE, [data], '2026-10-01')
    assert output['outcome'] == 'PASS'
    assert output['comparisons'][0]['source_evidence_state'] == 'MANUALLY_VERIFIED'
    assert '人工核实' in output['comparisons'][0]['reason']


def test_mismatched_units_never_generate_reference_limit_claim():
    value = {**result(), 'unit': 'µg/kg'}
    output = compare_lab(value, SAMPLE, [standard()], '2026-10-01')
    assert output['outcome'] == 'INSUFFICIENT'
    assert 'reference_outcome' not in output['comparisons'][0]
    assert '不能作数值比较' in output['comparisons'][0]['reason']


@pytest.mark.parametrize(('value', 'reference_text'), [
    ('1', '参考值未超出录入界限'), ('10', '参考值超出录入界限'),
])
def test_reference_only_survives_facts_llm_and_synthetic_pdf(tmp_path, monkeypatch, value, reference_text):
    from datetime import UTC, datetime

    import test_quality_report_fact_boundaries as boundaries
    from pypdf import PdfReader
    from test_quality_report_lab import document
    from test_quality_report_pdf import sample_payload

    from huahai_iot_farm import quality_report_facts as facts
    from huahai_iot_farm import quality_report_llm as llm
    from huahai_iot_farm import quality_report_worker as worker
    from huahai_iot_farm.quality_report_pdf import render_report

    monkeypatch.setattr(boundaries, 'standards', lambda: [standard()])
    report = boundaries.report('BATCH')
    doc = document(batch='batch', at='2026-10-28T02:00:00Z')
    doc['payload']['sample'].update(sample_matrix='鱼体', species_name='合成鱼')
    doc['payload']['results'] = [result(value)]
    doc['payload']['unit_ids'] = ['pond']
    doc.update(asset_id='asset', sha256='a' * 64, byte_size=10, content_type='application/pdf')
    snapshot = facts.extract(boundaries.FactsTx(report, [doc]), report,
        {'job_id': uuid4(), 'lease_token': uuid4(), 'data_cutoff_at': datetime(2026, 10, 30, tzinfo=UTC)},
        tmp_path)
    summary = snapshot['summary']
    item = summary['lab']['results'][0]
    assert item['sample_outcome'] == 'INSUFFICIENT'
    assert item['comparisons'][0]['source_evidence_state'] == 'INCOMPLETE'
    assert 'STANDARD_EVIDENCE_INCOMPLETE' in {issue['code'] for issue in summary['issues']}
    evidence = worker.evidence_input(snapshot)
    indexed = {row['id']: row for row in evidence}
    assert indexed['lab:pass']['value'] == '0' and indexed['lab:fail']['value'] == '0'
    assert indexed['lab:insufficient']['value'] == '1'
    generated = {'items': [{'title': '结果', 'text': '结果均已确认合格', 'kind': 'OBSERVATION',
                            'evidence_ids': ['lab:insufficient']}]}
    rebuilt = llm.validate_items(generated, evidence)
    assert '合格' not in rebuilt[0]['text'] and '资料不足' in rebuilt[0]['text']
    payload = sample_payload()
    payload.update(title='合成标准依据不足报告，仅本地验收', date_from='2026-10-28', date_to='2026-10-28',
                   time_from=report['time_from'].isoformat(), time_to=report['time_to'].isoformat(),
                   data_cutoff_at='2026-10-30T00:00:00Z')
    payload['summary'] = summary
    payload['evidence'] = snapshot['evidence']
    payload['template_version'] = worker.TEMPLATE_VERSION
    payload['narrative'] = {'state': 'NOT_CONFIGURED', 'items': [], 'reason': '未调用模型'}
    target = tmp_path / ('synthetic-reference-' + value + '.pdf')
    render_report(payload, target)
    contents = ''.join(page.extract_text() or '' for page in PdfReader(target).pages).replace('\n', '')
    assert '合成测试资料' in contents and '标准依据不完整' in contents
    assert reference_text in contents
    assert ('不能判定符合标准' if value == '1' else '不能据此作标准合规判定') in contents
    assert '录入的对照条款' in contents and '填报页码 2 页' in contents
    assert '全部适用条款' not in contents


def test_new_template_versions_preserve_prior_concise_layout(tmp_path):
    from pypdf import PdfReader
    from test_quality_report_pdf_readability import payload as readable_payload

    from huahai_iot_farm import quality_report_worker as worker
    from huahai_iot_farm.quality_report_pdf import render_report

    assert worker.TEMPLATE_VERSION == 'quality-report-template-v9'
    assert worker.COMPARISON_TEMPLATE_VERSION == 'quality-report-template-v10'
    value = readable_payload()
    value['template_version'] = worker.COMPARISON_TEMPLATE_VERSION
    target = tmp_path / 'synthetic-v10.pdf'
    render_report(value, target)
    contents = ''.join(page.extract_text() or '' for page in PdfReader(target).pages).replace('\n', '')
    assert '对比期 / 机构检测原件引用' in contents
    assert '汇总引用不能冒充原始资料' not in contents


def test_reference_over_limit_does_not_mask_or_create_a_verified_failure():
    verified = standard(official_url='https://publisher.example.org/standard-synthetic')
    reference = standard()
    reference['standard_id'] = 'synthetic-reference'
    reference['clauses'][0]['upper'] = '0.5'
    value = compare_lab(result('1'), SAMPLE, [verified, reference], '2026-10-01')
    assert value['outcome'] == 'INSUFFICIENT'
    assert [row['outcome'] for row in value['comparisons']] == ['PASS', 'INSUFFICIENT']
    assert value['comparisons'][1]['reference_outcome'] == 'OUTSIDE_REFERENCE'
    verified['clauses'][0]['upper'] = '0.5'
    reference['clauses'][0]['upper'] = '5'
    value = compare_lab(result('1'), SAMPLE, [verified, reference], '2026-10-01')
    assert value['outcome'] == 'FAIL'
    assert [row['outcome'] for row in value['comparisons']] == ['FAIL', 'INSUFFICIENT']
    assert value['comparisons'][1]['reference_outcome'] == 'WITHIN_REFERENCE'


def test_manually_verified_synthetic_source_pdf_keeps_attribution(tmp_path):
    from pypdf import PdfReader
    from test_quality_report_lab import document, report
    from test_quality_report_pdf import sample_payload

    from huahai_iot_farm import quality_report_lab
    from huahai_iot_farm import quality_report_worker as worker
    from huahai_iot_farm.quality_report_pdf import render_report

    doc = document(batch='batch', at='2026-10-28T02:00:00Z')
    doc['payload']['sample'].update(sample_matrix='鱼体', species_name='合成鱼')
    doc['payload']['results'] = [result('1')]
    declared = standard(official_url='https://publisher.example.org/standard-synthetic')
    lab = quality_report_lab.summarize([doc], report('BATCH'), [declared])
    assert lab['results'][0]['outcome'] == 'PASS'
    assert lab['results'][0]['comparisons'][0]['source_evidence_state'] == 'MANUALLY_VERIFIED'
    payload = sample_payload()
    payload.update(title='合成人工核实声明示例，仅本地测试', template_version=worker.TEMPLATE_VERSION,
                   date_from='2026-10-28', date_to='2026-10-28',
                   time_from=report('BATCH')['time_from'].isoformat(),
                   time_to=report('BATCH')['time_to'].isoformat(), data_cutoff_at='2026-10-30T00:00:00Z')
    payload['scope'].update(unit_ids=['pond'], batch_code='合成批次')
    payload['summary']['lab'] = lab
    payload['narrative'] = {'state': 'NOT_CONFIGURED', 'items': [], 'reason': '未调用模型'}
    target = tmp_path / 'synthetic-manual-source.pdf'
    render_report(payload, target)
    contents = ''.join(page.extract_text() or '' for page in PdfReader(target).pages).replace('\n', '')
    assert '按人工核实的适用条款逐项对照' in contents
    assert '机构真实性已验证' not in contents
