export interface PondAlert {
  risk_assessment?: import('./alertRuleCenterTypes').RiskAssessment | null
  alert_id: string
  unit_id: string
  station_id: string
  base_name: string
  /** 塘口编号；地块可以没有编号，这时是 null，位置按名称写 */
  pond_code: string | null
  pond_name: string
  alert_type: string
  type_label: string
  severity: 'WARNING' | 'CRITICAL'
  status: 'ACTIVE' | 'RECOVERED' | 'RETIRED'
  metric_label?: string | null
  value?: string | number | null
  unit?: string | null
  threshold_text?: string | null
  triggered_at: string
  observed_at?: string | null
  recovered_at?: string | null
  source_type: string
  test_only: boolean
  notification_generation?: number
  muted?: boolean
  message?: string
  show_base_name?: boolean
  location_label?: string
}
export interface PondAlertHealth {
  evaluation_state: 'NOT_STARTED' | 'RUNNING' | 'STALE'
  last_evaluated_at: string | null
  monitored_units: number
  units_without_sensors: number
  stale_units: number
  rule_count: number
  started_rule_count?: number | null
  pending_rule_count?: number | null
  unknown_rule_count?: number | null
  unconfigured_units?: number | null
  unknown_sensor_units?: number | null
  standard_incomplete_units?: number | null
  standard_conflict_units?: number | null
}
export interface PondAlertPage { items: PondAlert[]; health: PondAlertHealth; has_more: boolean; location_context?: { single_base: boolean; base_name: string | null } }
export interface PondAlertRule {
  rule_id: string
  metric_code: number
  enabled: boolean
  lower: string | null
  upper: string | null
  recovery_lower: string | null
  recovery_upper: string | null
  severity: 'WARNING' | 'CRITICAL'
  sustain_seconds: number
  recovery_seconds: number
  stale_after_seconds: number
}
export interface PondAlertSettings {
  unit_id: string
  version: number
  rules: PondAlertRule[]
  base_rules?: PondAlertRule[]
  protection_summary?: import('./speciesAlertTypes').SpeciesProtectionSummary
  notification_policy: { mode: 'DISABLED' | 'RESPONSIBLE_AND_DESIGNATED' | 'ALL_AUTHORIZED'; recipient_user_ids: string[]; repeat_seconds: number | null }
  metric_options: Array<{ code: number; label: string; unit: string }>
  channels: { screen: string; miniapp: string }
}
export const pondAlertTime = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }).format(new Date(value)) : '时间未提供'

export const alertLabel = (typeLabel: string, metricLabel?: string | null) => metricLabel && !typeLabel.includes(metricLabel) ? metricLabel + ' · ' + typeLabel : typeLabel
