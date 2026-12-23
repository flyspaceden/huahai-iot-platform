import type { LabCategory, LabScope } from './labDocumentCategory'
export interface QualityComparisonSelection { mode: 'PREVIOUS_EQUAL_DAYS' | 'CUSTOM'; date_from?: string; date_to?: string }
export interface QualityComparisonWindow { time_from: string; time_to: string; time_zone: string; date_from?: string; date_to?: string; unit_id?: string; duration_seconds?: string }
export interface QualityComparisonSpec extends QualityComparisonWindow { version: 1; selector: QualityComparisonSelection }
export interface QualityPeriodComparison {
  state: 'READY' | 'PARTIAL' | 'INSUFFICIENT'; policy_version: string; data_cutoff_at: string
  windows: { current: QualityComparisonWindow; reference: QualityComparisonWindow }
  water: QualityPeriodChannel[]; environment: QualityPeriodChannel[]
  production: Array<{ field: string; label: string; state: string; current: string | null; reference: string | null; current_unit: string | null; reference_unit: string | null; difference: string | null; percentage: string | null; percentage_state: string; notes: Array<{ code: string; message: string }> }>
  alerts: { current: QualityPeriodAlerts; reference: QualityPeriodAlerts; shared_event_count: number; involved_difference: number; newly_triggered_difference: number; notes: Array<{ code: string; message: string }> }
  limitations: Array<{ code: string; message: string }>
}
export interface QualityPeriodAlerts { involved: number; forecast: number; newly_triggered: number; continuing: number }
export interface QualityPeriodChannel { key: string; label: string; unit: string | null; metric_code: number; state: string; current_key: string | null; reference_key: string | null; current: QualityPeriodSide | null; reference: QualityPeriodSide | null; differences: Record<string, string>; notes: Array<{ code: string; message: string }> }
export interface QualityPeriodSide { sample_count: number; valid_count: number; excluded_count: number; minimum?: string | null; maximum?: string | null; mean?: string | null; range?: string | null; last_value?: string | number | null; statistic_kind?: string; coverage_state?: string; coverage_seconds?: number | null; max_gap_seconds?: number | null }
export type QualityView = 'reports' | 'labDocuments' | 'reportStandards'
export const qualityDataPermissions = ['reports.read', 'reports.generate', 'reports.download', 'lab.read', 'lab.edit', 'report_standards.read', 'report_standards.configure']
export const qualityPermissions = [...qualityDataPermissions, 'lab.external_configure']
export interface QualityPermissions { can_read: boolean; can_generate: boolean; can_download: boolean; can_read_lab: boolean; can_edit_lab: boolean; can_read_standards: boolean; can_configure_standards: boolean; can_edit_company_lab?: boolean }
export interface QualityUnit { can_generate: boolean; can_edit_lab: boolean; unit_id: string; unit_type?: string; station_id: string; code: string | null; name: string; base_name: string; business_timezone: string | null; timezone_version: number | null }
export interface QualityBatch { can_generate: boolean; can_edit_lab: boolean; batch_id: string; batch_code: string; species_name: string | null; status: string; unit_ids: string[]; start_date: string | null; end_date: string | null; business_timezone?: string | null; timezone_version?: number | null }
export interface QualityStation { station_id: string; base_name: string; can_edit_lab: boolean }
export interface QualityOptions { metric_options?: Array<{ code: number; label: string; unit: string }>; unit_options: QualityUnit[]; batch_options: QualityBatch[]; station_options?: QualityStation[]; permissions: QualityPermissions }
export interface QualityReport { comparison?: QualityComparisonSpec; report_id: string; report_type: 'POND_PERIOD' | 'BATCH'; title: string; unit_id: string | null; batch_id: string | null; unit_ids: string[]; date_from: string; date_to: string; time_zone: string; latest_version: number | null; pending_update: boolean; update_state?: 'PENDING' | 'RUNNING' | 'FAILED' | 'CURRENT'; update_error?: string; current_job_id?: string | null; last_job_id?: string | null; batch_status?: 'PLANNED' | 'ACTIVE' | 'COMPLETED' | 'CANCELLED' | null; awaiting_batch_completion?: boolean; created_at?: string; updated_at: string }
export type QualityJobStatus = 'PENDING' | 'RUNNING' | 'SUCCEEDED' | 'FAILED'
export interface QualityJob { job_id: string; report_id: string; status: QualityJobStatus; version: number | null; error: string; created_at: string; updated_at: string }
export interface QualityGeneration { report_id: string; job_id: string; status: QualityJobStatus; replayed: boolean }
export interface QualityPreview { current_period?: QualityComparisonWindow; comparison?: QualityComparisonSpec; available: boolean; counts: { production_records: number | null; photos: number | null; lab_documents: number | null; valid_samples: number | null }; issues: Array<{ code: string; message: string }>; data_cutoff_at: string }
export const qualityStatusLabels: Record<QualityJobStatus, string> = { PENDING: '排队生成', RUNNING: '正在生成', SUCCEEDED: '已出具', FAILED: '生成失败' }
export interface LabSample { institution: string | null; report_number: string | null; sample_number: string | null; sample_matrix: string | null; species_name: string | null; sampled_at: string | null; sample_date: string | null; report_date: string | null; sampling_location: string | null }
export interface LabResult { name: string; raw_result: string; qualifier: 'VALUE' | 'LT' | 'LE' | 'GT' | 'GE' | 'NOT_DETECTED' | 'UNREADABLE' | 'MISSING'; value: string | null; unit: string | null; method: string | null; lod: string | null; loq: string | null; page: number | null; analyte_form: string | null }
export interface LabDocument { document_id: string; title?: string; unit_id: string | null; batch_id: string | null; current_version: number; status: 'ACTIVE' | 'INACTIVE'; updated_at: string; created_at?: string; category?: LabCategory; scope_level?: LabScope; station_ids?: string[]; unit_ids?: string[]; valid_until?: string | null }
export interface LabVersion { document_id: string; version: number; asset_id: string; title: string; unit_id: string | null; batch_id: string | null; sample: LabSample; results: LabResult[]; status: 'ACTIVE' | 'INACTIVE'; reason: string; created_at: string; created_by: string; institution_verified: false; asset?: { asset_id: string; content_type: string; filename: string | null; byte_size: number; sha256: string } }
export interface LabDetail { can_open_original: boolean; is_historical?: boolean; document: LabDocument; version: LabVersion; permissions: QualityPermissions }
export interface ReportStandardClause { metric_code?: number | null; name: string; matrix: string | null; species_name: string | null; analyte_form: string | null; unit: string; method: string | null; lower: string | null; upper: string | null; page: number | null; verified: boolean }
export interface StandardAttachment { asset_id: string; sha256: string; byte_size: number; content_type: 'application/pdf'; page_count: number; index_version: 'STANDARD_PDF_PAGE_INDEX_V1' }
export function validStandardAttachment(value: unknown): value is StandardAttachment {
  if (!value || typeof value !== 'object') return false
  const item = value as StandardAttachment
  return typeof item.asset_id === 'string' && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(item.asset_id)
    && typeof item.sha256 === 'string' && /^[0-9a-f]{64}$/.test(item.sha256)
    && Number.isSafeInteger(item.byte_size) && item.byte_size > 0 && item.byte_size <= 20_000_000
    && Number.isSafeInteger(item.page_count) && item.page_count > 0 && item.page_count <= 1000
    && item.content_type === 'application/pdf' && item.index_version === 'STANDARD_PDF_PAGE_INDEX_V1'
}
export interface ReportStandard { standard_id: string; version: number; title: string; number: string; version_label: string; category: 'WATER' | 'PRODUCT' | 'COMPANY'; official_url: string | null; asset_id: string | null; source_attachment?: StandardAttachment; effective_from: string | null; effective_until: string | null; status: 'DRAFT' | 'VERIFIED'; clauses: ReportStandardClause[]; reason: string; updated_at: string }
export interface QualityStandardComparison { source_evidence_state?: 'INCOMPLETE' | 'MANUALLY_VERIFIED'; source_attachment?: StandardAttachment; value?: string | null; minimum?: string | null; maximum?: string | null; unit?: string | null; lower?: string | null; upper?: string | null; standard_unit?: string | null; standard_id: string; standard_version: number; standard_number: string; clause_page: number | null; outcome: 'PASS' | 'FAIL' | 'INSUFFICIENT'; reason: string }
export interface QualityEvidence { source_version?: number; id: string; kind: string; label: string; source_id: string; revision_id: string | null; can_open: boolean; path: string | null }
export interface QualityMonitoringChannel { key: string; unit_id: string; point_id: string; gateway_id: string; channel_id: string; metric_code: number; label: string; unit: string; position_version: number | null; sample_count: number; valid_count: number; excluded_count: number; minimum: string | null; maximum: string | null; mean: string | null; range: string | null; first_at: string | null; last_at: string | null; max_gap_seconds: number | null; coverage_basis?: string; coverage_seconds: number | null; coverage_state: 'KNOWN' | 'UNKNOWN'; daily: Array<{ date: string; sample_count: number; minimum: string | null; maximum: string | null; mean: string | null; range: string | null; periods: Array<{ name: string; sample_count: number; minimum: string | null; maximum: string | null; mean: string | null }> }> }
export interface QualityReportAlert { event_id: string; unit_id: string; base_name: string; unit_name: string; title: string; alert_type: string; severity: string; status: string; triggered_at: string | null; recovered_at: string | null; rule_version: number | null; duration_state: 'RECORDED_INTERVAL' | 'OPEN' | 'UNPROVEN'; duration_seconds: number | null }
export interface QualityEnvironmentValues { sample_count: number; valid_count: number; excluded_count: number; minimum: string | null; maximum: string | null; mean: string | null; range: string | null; last_value: string | number | null; last_at: string | null }
export interface QualityEnvironmentChannel extends QualityEnvironmentValues { excluded_reasons?: Record<string, number>; key: string; source_version?: number | null; config_revision?: number | null; metric_code: number; label: string; unit: string | null; point_id: string | null; channel_id: string | null; statistic_kind: 'SAMPLE_VALUES' | 'RAW_LAST_ONLY'; statistic_note: string; daily: Array<QualityEnvironmentValues & { date: string; hours: Array<QualityEnvironmentValues & { name: string }> }> }
export type QualityEnvironmentState = 'AVAILABLE' | 'NO_VALID_OBSERVATIONS' | 'NO_PROVABLE_OBSERVATIONS' | 'NO_CONFIGURED_SOURCE'
export interface QualityWeatherObserved { scope: 'CONFIGURED_GOVERNED_ENVIRONMENT_METRICS'; sample_count: number; valid_samples: number; basis: string; stations: Array<{ station_id: string; station_name: string; business_timezone: string | null; time_zone_basis: string; timezone_version: number | null; state: QualityEnvironmentState; source_coverage_state: 'NOT_CONFIGURED' | 'COMPLETE' | 'PARTIAL'; source_coverage_note: string; source_versions: number; sample_count: number; valid_samples: number; excluded_samples: number; daily_state: 'KNOWN' | 'TIME_ZONE_UNKNOWN'; channels: QualityEnvironmentChannel[] }> }
export interface QualityReportWeather { state: 'SAVED_FORECAST' | 'NO_SAVED_FORECAST'; station_count: number; forecast_batches: number; forecast_points: number; invalid_fields: number; temperature_min_c: string | null; temperature_max_c: string | null; basis: string; observed?: QualityWeatherObserved; observed_state: 'NOT_AGGREGATED' | QualityEnvironmentState; issues: Array<{ code: string; message: string }> }
export interface QualityLabSampleSummary { sample_id?: string; sample_version?: number; document_id: string; document_version: number; title: string; institution: string | null; report_number: string | null; sample_number: string | null; sample_matrix: string | null; species_name: string | null; sampled_at: string | null; sample_date: string | null; sampling_day_local: string | null; sampling_timezone: string | null; date_precision: 'INSTANT' | 'DATE_ONLY' | 'UNKNOWN'; unit_id: string | null; batch_id: string | null; subject_scope: 'DECLARED_BATCH_SAMPLE' | 'POND_CONTEXT_SAMPLE' | 'POND_SAMPLE'; scope_note: string }
export interface QualityProduction {
  statistics_scope?: 'POND_CONTEXT_NOT_BATCH_ALLOCATION' | 'POND_PERIOD'
  records: number; feeding_kg: string; stock_count: string | null; supplement_count?: string | null
  mortality_count: string | null; harvest_count: string | null
  transfer_in_count: string | null; transfer_out_count: string | null
  stock_weight_kg?: string | null; stock_known_weight_kg?: string | null; stock_missing_weight_lines?: number
  supplement_weight_kg?: string | null; supplement_known_weight_kg?: string | null; supplement_missing_weight_lines?: number
  mortality_weight_kg?: string | null; mortality_known_weight_kg?: string | null; mortality_missing_weight_lines?: number
  harvest_weight_kg?: string | null; harvest_known_weight_kg?: string | null; harvest_missing_weight_lines?: number
  transfer_in_weight_kg?: string | null; transfer_out_weight_kg?: string | null
  transfer_in_missing_weight_lines?: number; transfer_out_missing_weight_lines?: number
  estimated_records: number; unreviewed_records: number
}
export interface QualityBusinessLabels {
  unit: string; units: string; species: string; stock: string; supplement: string; harvest: string
  monitoring: string; monitoring_subject: string; whole_unit: string; count_unit: string | null
}
export interface QualityVersion {
  test_only?: boolean
  scope?: { species_name?: string | null; batch_status?: 'PLANNED' | 'ACTIVE' | 'COMPLETED' | 'CANCELLED' | null; batch_lifecycle_issue_state?: 'NONE' | 'CLOSURE_CONFLICT' | null; period_correction_only?: boolean }
  report_id: string; version: number; status: 'FORMAL'; title: string; date_from: string; date_to: string; time_from: string; time_to: string; time_zone: string; data_cutoff_at: string; created_at: string; asset_id: string; pdf_sha256: string; sources_sha256: string; content_sha256: string
  summary: {
    business_labels?: QualityBusinessLabels
    comparison?: QualityPeriodComparison
    test_only?: boolean
    inventory?: { company_direct_issue_kg: string | null; base_direct_issue_kg: string | null; allocated_kg: string | null; returned_kg: string | null; current_unused_kg: string | null; basis: string }
    context?: { stages: { state: 'HAS_REFERENCES' | 'NO_REFERENCES'; changes: number; date_only_changes: number; later_recorded_changes: number; unknown_standard_changes: number; basis: string }; baselines: { versions: number; reconfirm_required: number; unknown: number; reference_only: number; basis: string } }
    weather?: QualityReportWeather
    production: QualityProduction
    monitoring: { sample_count: number; valid_samples: number; excluded_samples: number; channels: QualityMonitoringChannel[]; standard_comparisons?: Array<QualityStandardComparison & { channel_key: string; metric_code: number; label: string; unit: string }> }
    alerts: { count: number; items?: QualityReportAlert[] }; photos: { count: number; unknown_date_count: number }
    lab: { documents_count: number; documents?: QualityLabSampleSummary[]; available_results?: number; failed_sample_results?: number; failed_documents?: number; results: Array<LabResult & { document_id?: string; document_version?: number; sample_id?: string; sample_version?: number; sample_outcome?: 'PASS' | 'FAIL' | 'INSUFFICIENT'; sample_reason?: string; subject_scope?: string; scope_note?: string; outcome: 'PASS' | 'FAIL' | 'INSUFFICIENT'; reason: string; comparisons?: QualityStandardComparison[] }> }
    issues: Array<{ code: string; message: string; evidence_ids: string[] }>
    limitations?: Array<{ code: string; message: string; evidence_ids: string[] }>
  }
  narrative: { state: 'READY' | 'NO_DATA' | 'NOT_CONFIGURED' | 'FAILED' | 'REJECTED'; evidence?: Array<{ id: string; label: string; value: unknown; unit?: string; status?: string }>; provider_code: string | null; model: string | null; prompt_version: string; input_sha256: string; items: Array<{ title: string; text: string; kind: 'OBSERVATION' | 'ASSOCIATION' | 'MISSING_DATA'; evidence_ids: string[] }>; reason: string; /** 未生成的原因码；AI_NOT_ENTITLED / AI_EXPIRED / AI_QUOTA_EXHAUSTED = 被 AI 会员拦下（不是解读失败） */ error_code?: string | null }
  evidence: QualityEvidence[]
}
export interface QualityDetail { report: QualityReport; version: QualityVersion | null; permissions: QualityPermissions }

export interface QualityPendingCommand { kind: 'REPORT' | 'LAB' | 'STANDARD'; path: string; body: Record<string, unknown> }
