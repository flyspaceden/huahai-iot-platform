import type { QualityDetail, QualityOptions } from './qualityReportTypes'
export const reportOptions: QualityOptions = { unit_options: [{ unit_id: 'pond', unit_type: 'POND', can_generate: true, can_edit_lab: true, station_id: 'base', code: '34', name: '34号塘', base_name: '海湾基地', business_timezone: 'Asia/Shanghai', timezone_version: 1 }], batch_options: [], permissions: { can_read: true, can_generate: true, can_download: true, can_read_lab: true, can_edit_lab: true, can_read_standards: true, can_configure_standards: true } }
export function reportDetail(): QualityDetail {
  return {
    report: { report_id: 'report', report_type: 'POND_PERIOD', title: '34号塘时段报告', unit_id: 'pond', batch_id: null, unit_ids: ['pond'], date_from: '2026-10-01', date_to: '2026-10-20', time_zone: 'Asia/Shanghai', latest_version: 2, pending_update: true, updated_at: '' },
    permissions: { ...reportOptions.permissions },
    version: { report_id: 'report', version: 2, status: 'FORMAL', title: '34号塘时段报告', date_from: '2026-10-01', date_to: '2026-10-20', time_from: '2026-09-30T16:00:00Z', time_to: '2026-10-20T16:00:00Z', time_zone: 'Asia/Shanghai', data_cutoff_at: '2026-10-21T00:00:00Z', created_at: '2026-10-21T00:01:00Z', asset_id: 'pdf', pdf_sha256: 'a'.repeat(64), sources_sha256: 'b'.repeat(64), content_sha256: 'c'.repeat(64),
      summary: { production: { records: 4, feeding_kg: '123.4500', stock_count: null, mortality_count: '5', harvest_count: null, transfer_in_count: null, transfer_out_count: null, estimated_records: 1, unreviewed_records: 2 }, monitoring: { sample_count: 15, valid_samples: 12, excluded_samples: 3, channels: [] }, alerts: { count: 2 }, photos: { count: 3, unknown_date_count: 1 }, lab: { documents_count: 1, results: [{ name: '检测项目甲', raw_result: '未检出', qualifier: 'NOT_DETECTED', value: null, unit: 'mg/kg', method: null, lod: '0.005', loq: null, page: 2, analyte_form: null, outcome: 'INSUFFICIENT', reason: '缺少适用条款' }] }, issues: [{ code: 'MONITORING_GAPS', message: '部分时段缺少有效采样。', evidence_ids: ['e1'] }] },
      narrative: { state: 'READY', provider_code: 'test', model: 'test', prompt_version: 'v1', input_sha256: 'd'.repeat(64), items: [{ title: '养殖记录', text: '本区间已记录投喂，仍有资料待核对。', kind: 'OBSERVATION', evidence_ids: ['e1'] }], reason: '' },
      evidence: [{ id: 'e1', kind: 'PRODUCTION', label: '10月1日投喂记录', source_id: 'record', revision_id: 'rev', can_open: false, path: null }],
    },
  }
}
