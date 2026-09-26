import json

from huahai_iot_admin.local_manual_fields import extract_local_fields


def sample(text="", tables=()):
    return {"pages": [{"number": 5, "text": text, "tables": tables}]}


def test_explicit_table_and_serial_facts_have_provenance_not_defaults():
    result = extract_local_fields(sample("波特率9600，8N1", [[['寄存器', '名称'], ['0x0000', '温度']]]))
    assert len(result['review_fields']) == 2
    assert result['review_fields'][1]['page'] == 5
    assert '0x0000' in result['review_fields'][1]['value']
    assert 'blocks' not in result
    assert result['issues']


def test_ec_wrong_read_crc_is_flagged_without_correcting_original():
    result = extract_local_fields(sample('发送：01 03 00 00 00 01 C4 0B'))
    assert 'C4 0B' in result['review_fields'][0]['value']
    assert any('84 0A' in issue for issue in result['issues'])


def test_ec_compact_pdf_frame_is_flagged_without_model_or_device_write():
    result = extract_local_fields(sample('主机发送命令：010300000001C40B'))
    assert result['review_fields'][0]['value'] == '01 03 00 00 00 01 C4 0B'
    assert any('84 0A' in issue for issue in result['issues'])


def test_valid_crc_and_write_samples_are_not_reported_as_bad_read():
    result = extract_local_fields(sample('01 03 00 00 00 02 C4 0B\n00 06 00 01 21 E5'))
    assert len(result['review_fields']) == 1
    assert not any('校验码不一致' in issue for issue in result['issues'])


def test_unknown_text_has_no_invented_defaults():
    assert extract_local_fields(sample('Register 0 Temperature')) == {'review_fields': [], 'issues': []}


def test_utf8_budget_and_duplicates_are_bounded():
    text = '\n'.join('波特率' + str(i) + '字' * 500 for i in range(200))
    result = extract_local_fields(sample(text))
    assert len(json.dumps({'review_fields': result['review_fields']}, ensure_ascii=False).encode()) < 32768
    assert len(result['review_fields']) <= 64
    assert any('容量' in issue for issue in result['issues'])
    assert len(extract_local_fields(sample('8N1\n8N1'))['review_fields']) == 1
