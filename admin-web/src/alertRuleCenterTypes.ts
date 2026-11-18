export type AlertInputSource = '' | 'WATER' | 'WEATHER_OBSERVED' | 'WEATHER_FORECAST'
export interface RuleCondition {
  op: 'compare' | 'all' | 'any'
  source?: AlertInputSource
  metric_code?: number
  statistic?: string
  comparison?: string
  value?: string
  window_seconds?: number
  minimum_samples?: number
  max_gap_seconds?: number
  minimum_coverage_percent?: number
  baseline_id?: string
  baseline_version?: number
  timezone?: string
  forecast_hours?: number
  point_id?: string
  channel_id?: string
  reference_point_id?: string
  reference_channel_id?: string
  reference_role?: string
  measurement_role?: string
  alignment_seconds?: number
  conditions?: RuleCondition[]
}
export interface RiskAssessment { nature: 'INDIRECT_RISK'; title: string; targets: string[]; summary: string; recommendation: string; limitation: string; basis: string }
export interface RiskTemplate { code: string; title: string; summary: string; limitation: string; definition: AlertRuleDefinition }
export interface AlertRuleDefinition {
  risk_profile?: string
  risk_basis?: string
  title: string
  condition: RuleCondition
  severity: 'WARNING' | 'CRITICAL'
  sustain_seconds?: number
  recovery_seconds?: number
  stale_after_seconds?: number
  unit_ids: string[]
  species_ids?: string[]
  standard_ids?: string[]
  time_window?: { start: string; end: string; timezone: string }
}
export interface AlertLibraryRule {
  rule_id: string
  title: string
  version: number
  status: 'DRAFT' | 'ENABLED' | 'DISABLED'
  draft_definition: AlertRuleDefinition
  active_definition: AlertRuleDefinition | null
  active_version: number | null
  effective_at?: string | null
  updated_at?: string | null
  permissions: { can_edit: boolean; can_activate: boolean }
}
export interface RulePointOption { unit_id: string; point_id: string; name: string; metric_codes: number[]; attribution_state: string; channel_options?: Array<{ channel_id: string; name: string; metric_code: number }> }
export interface RuleMetricOption { code: number; label: string; unit: string; sources?: string[]; rule_sources?: string[]; execution_state?: string; version_id?: string | null; version_no?: number | null; catalog_hash?: string }
export const sourceLabels: Record<string, string> = { WATER: '塘水实测', WEATHER_OBSERVED: '气象实测', WEATHER_FORECAST: '天气预报' }
export const statisticLabels: Record<string, string> = { LATEST: '最新值', MIN: '窗口最低值', MAX: '窗口最高值', DAY_RANGE: '当日振幅', RANGE: '滚动窗口振幅', CHANGE: '窗口首末变化', PERCENT_CHANGE: '窗口首末变化率', RATE_PER_HOUR: '每小时变化量', DEVIATION_PERCENT: '相对已确认基线偏差率', SPATIAL_DIFFERENCE: '两测点差值' }
export const comparisonLabels: Record<string, string> = { LT: '低于', LTE: '不高于', GT: '高于', GTE: '不低于' }
export const newCondition = (): RuleCondition => ({ op: 'compare', source: '', statistic: '', comparison: '', value: '' })
export const newRuleDefinition = (): AlertRuleDefinition => ({ title: '', condition: newCondition(), severity: 'WARNING', unit_ids: [] })
export const ruleValueUnit = (unit: string, statistic = '') => ['PERCENT_CHANGE', 'DEVIATION_PERCENT'].includes(statistic) ? '%' : statistic === 'RATE_PER_HOUR' ? unit + '/小时' : unit
export const ruleMetricsForSource = (metrics: RuleMetricOption[], source: AlertInputSource | undefined) => metrics.filter(metric => metric.rule_sources ? Boolean(source && metric.rule_sources.includes(source) && metric.execution_state === 'READY') : source === 'WATER' ? metric.code >= 41200 && metric.code < 41300 : source === 'WEATHER_FORECAST' ? metric.code === 41101 : source === 'WEATHER_OBSERVED' ? [41101, 41102, 41103, 41104, 41105, 41115, 41116, 41117, 41120].includes(metric.code) : false)
export const conditionPreview = (condition: RuleCondition, metrics: RuleMetricOption[], depth = 0): string => {
  if (!condition || typeof condition !== 'object' || !['compare', 'all', 'any'].includes(condition.op)) return '判断条件待补充'
  if (depth > 6) return '条件层级超出支持范围，请修改草稿'
  if (condition.op !== 'compare') {
    const conditions = Array.isArray(condition.conditions) ? condition.conditions : []
    return conditions.length ? `${condition.op === 'all' ? '全部满足' : '任一满足'}（${conditions.map(row => conditionPreview(row, metrics, depth + 1)).join('；')}）` : '待完善条件'
  }
  const metric = metrics.find(row => row.code === condition.metric_code)
  return [sourceLabels[condition.source ?? ''] ?? '来源待选', metric?.label ?? '指标待选', statisticLabels[condition.statistic ?? ''] ?? '统计方式待选', comparisonLabels[condition.comparison ?? ''] ?? '比较待选', condition.value || '阈值待填', ruleValueUnit(metric?.unit ?? '', condition.statistic)].filter(Boolean).join(' ')
}
export const ruleStatusLabels = { DRAFT: '草稿', ENABLED: '已启用', DISABLED: '已禁用' }

export function invalidateAlertAccess(reason: unknown) {
  const denied = Boolean(reason && typeof reason === 'object' && ('status' in reason && [401, 403].includes(Number(reason.status)) || 'reasonCode' in reason && /AUTH|FORBIDDEN|SCOPE/.test(String(reason.reasonCode))))
  if (denied) window.dispatchEvent(new Event('huahai-alert-access-ended'))
  return denied
}
