from pypdf import PdfReader
from test_quality_report_comparison import channel, identity, snapshot, window
from test_quality_report_comparison_pdf import comparison_payload

from huahai_iot_farm.quality_report_comparison import compare_periods
from huahai_iot_farm.quality_report_pdf import render_report


def test_synthetic_comparison_pdf_uses_consistent_window_and_recorded_context(tmp_path):
    payload = comparison_payload()
    payload.update(title='合成同塘两期报告，仅本地验收', date_from='2026-10-03', date_to='2026-10-05')
    payload['scope']['unit_ids'] = ['pond']
    current = snapshot([channel('7', minimum='5', maximum='8', range='3'),
                        channel('1', minimum='0', range='6', label='未对齐酸碱度探头',
                                comparison_identity=None, unit='pH', metric_code=41203)],
                       feeding_kg='100', quantity_unit=None)
    reference = snapshot([channel('5', minimum='3', maximum='6', range='3')],
                         feeding_kg='0', quantity_unit=None)
    for side, mean in ((current, '5'), (reference, '4.5')):
        environmental = channel(mean, label='空气温度', unit='℃', metric_code=41101,
                                comparison_identity=identity(scope_id='base-air', unit='℃',
                                                             metric_code=41101),
                                statistic_kind='SAMPLE_VALUES')
        side['summary']['weather']['observed'] = {
            'valid_samples': 9, 'stations': [{'station_id': 'base-air', 'station_name': '海湾基地环境',
                                               'channels': [environmental]}],
        }
    current_window = window(2)
    current_window['time_to'] = payload['time_to']
    payload['summary']['comparison'] = compare_periods(
        current, reference, current_window=current_window, reference_window=window()
    )
    monitoring = current['summary']['monitoring']
    monitoring['channels'][0].update(position_version=1, point_id='point', channel_id='co2-channel')
    monitoring.update(sample_count=20, excluded_samples=2)
    payload['summary'].update(monitoring=monitoring, production=current['summary']['production'],
                              alerts={'count': 0, 'items': []}, photos={'count': 0, 'unknown_date_count': 0},
                              lab={'documents_count': 0, 'results': [], 'documents': []}, issues=[])
    payload['narrative'] = {'state': 'NOT_CONFIGURED', 'items': [], 'reason': '未调用模型'}
    payload['evidence'] = []
    target = tmp_path / 'synthetic-comparison.pdf'
    render_report(payload, target)
    contents = ''.join(page.extract_text() or '' for page in PdfReader(target).pages).replace('\n', '')
    for expected in ('合成测试资料', '2026-10-03 至 2026-10-05', '2026-10-03 08:00:00+08:00',
                     '2026-10-01 08:00:00+08:00', '两期比较', '来源未对齐', '未调用模型'):
        assert expected in contents
