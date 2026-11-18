import type { ReactNode } from 'react'
import type { FarmResource } from './farmTypes'
import { alertLabel, pondAlertTime } from './pondAlertTypes'
import { conditionPreview, statisticLabels, sourceLabels, type RuleCondition, type RuleMetricOption } from './alertRuleCenterTypes'
import './alert-rule-center.css'
import './risk-presentation.css'
const str = (value: unknown) => typeof value === 'string' ? value : ''
const obj = (value: unknown): FarmResource => value && typeof value === 'object' && !Array.isArray(value) ? value as FarmResource : {}
const factLabels: Record<string, string> = { risk_assessment: '风险分析', risk_basis: '阈值与持续时间依据', summary: '分析', recommendation: '建议', limitation: '判断限制', basis: '阈值依据', targets: '关联项目', nature: '判断性质', point_profile: '当时测点位置', recorded_at: '登记时间', position_valid_until: '该位置有效截止', point_name: '测点', profile_version: '测点档案版本', layer: '水层', depth_m: '水面下深度（米）', actual_at: '位置实际时间', movement_actual_at: '最近移位时间', position_context_at: '位置评价起点', current_value: '当时数值', threshold: '触发条件', metric_label: '指标', unit: '单位', severity: '等级', sustain_seconds: '异常持续（秒）', recovery_seconds: '恢复持续（秒）', stale_after_seconds: '数据有效期（秒）', rule_version: '规则版本', sources: '当时来源阶段', standards: '当时公司标准', weather_source: '当时气象来源', weather_sources: '当时气象来源', forecast_batches: '当时预报批次', metric_bindings: '指标版本', metric_name: '指标', metric_unit: '单位', metric_version: '指标版本', effective_since: '配置生效时间', proof_at: '初态证明时间', requires_input_proof: '仍需输入证明', result_missing: '缺失判断依据', applicability: '适用状态', context: '配置依据', context_segments: '历史配置分段', history_context: '历史配置依据', interval_initial_state: '区间初始依据', started_before_interval: '区间前已开始', clock_at: '评价时间', context_start_at: '前置依据开始', evaluation_count: '评价次数', start_at: '开始时间', end_at: '结束时间', rule_version_id: '规则版本依据', baseline_versions: '基线版本', standard_versions: '标准版本', stage_versions: '来源阶段版本', source_versions: '气象来源版本', late_confirmed_baselines: '事后确认基线', observed_at: '依据时间', triggered_at: '触发时间', recovered_at: '恢复时间', checked_at: '检查时间', missing: '缺数或限制', truncated: '样本已截断', segments: '候选异常时段', action: '变化', at: '时间', result: '判断结果', state: '状态', truth: '判断结果', value: '数值', sample_count: '样本数', coverage_percent: '窗口覆盖率', max_gap_seconds: '最大间隔（秒）', reason: '原因', message: '说明', input_value: '使用数值', baseline_value: '基线值', source: '数据来源', input_source: '数据来源', issued_at: '预报发布时间', expires_at: '预报有效截止', source_version: '来源版本', valid_at: '预测有效时间', condition: '判断条件', op: '条件关系', definition: '规则配置', _company_rule: '当时执行规则', matched_sources: '当时养殖来源', source_label: '养殖来源', arrival_at: '来源日期', standard_version: '标准版本', company_rule_version: '规则生效版本', lower: '下限', upper: '上限', measurement_role: '测点角色', comparison: '比较关系', statistic: '统计方式', evidence: '采集依据', samples: '使用样本', inputs: '输入事实', conditions: '条件', children: '条件', condition_result: '条件判断', issues: '缺口', effective_at: '生效时间', time: '采样时间', timestamp: '采样时间', unit_name: '塘口', species_name: '品种', stage_name: '阶段', title: '规则', version: '版本', changed_at: '变更时间', status: '状态' }
const valueLabels: Record<string, string> = { INDIRECT_RISK: '间接风险推断', TRUE: '成立', FALSE: '不成立', UNKNOWN: '无法判断', MATCH: '成立', NO_MATCH: '不成立', READY: '依据已齐', KNOWN: '依据明确', INACTIVE: '未处于异常', VERSION_BASIS_READY: '版本依据已齐', DATE_UNCERTAIN: '仅知日期，日内无法判断', INSTANT: '准确时间', DATE_ONLY: '仅知日期', ACTIVE: '正在异常', RECOVERED: '已恢复', RETIRED: '已停止监测', DRAFT: '草稿', ENABLED: '已启用', DISABLED: '已禁用', WARNING: '预警', CRITICAL: '紧急', CANDIDATE: '待确认', CONFIRMED: '已确认', NOT_CONFIGURED: '未设置', UNPROVEN: '依据待核', CONFLICT: '存在冲突', RESOLVED: '已核实', OPEN: '开始异常', RECOVER: '恢复', all: '全部满足', any: '任一满足', compare: '数值比较', ...statisticLabels, ...sourceLabels }
const evidenceTimeFields = new Set(['observed_at', 'triggered_at', 'recovered_at', 'checked_at', 'issued_at', 'expires_at', 'valid_at', 'arrival_at', 'effective_at', 'changed_at', 'time', 'timestamp', 'start_at', 'end_at', 'context_start_at', 'clock_at', 'effective_since', 'proof_at', 'actual_at', 'movement_actual_at', 'position_context_at', 'recorded_at', 'position_valid_until'])
export function Evidence({ value, metrics = [], depth = 0, field = '' }: { value: unknown; metrics?: RuleMetricOption[]; depth?: number; field?: string }): ReactNode {
  if (value === null || value === undefined) return '未提供'
  if (depth > 16) return '依据层级超出支持范围，请联系管理员核对'
  if (typeof value === 'boolean') return field === 'started_before_interval' ? value ? '是' : '否' : value ? '成立' : '不成立'
  if (typeof value !== 'object') {
    if (typeof value === 'string' && evidenceTimeFields.has(field) && /T.*(?:Z|[+-]\d{2}:\d{2})$/i.test(value) && Number.isFinite(Date.parse(value))) return pondAlertTime(value)
    return field === 'metric_code' ? metrics.find(metric => metric.code === Number(value))?.label ?? '指标待核对' : valueLabels[String(value)] ?? String(value)
  }
  if (Array.isArray(value)) return value.length ? <ol>{value.map((item, index) => <li key={index}><Evidence value={item} metrics={metrics} depth={depth + 1} field={field} /></li>)}</ol> : '无'
  const record = value as FarmResource
  if (record.op === 'compare' || record.op === 'all' || record.op === 'any') return <span>{conditionPreview(record as unknown as RuleCondition, metrics)}</span>
  const entries = Object.entries(record).filter(([key]) => Object.hasOwn(factLabels, key) || key === 'metric_code')
  return entries.length ? <dl className="alert-result-facts">{entries.map(([key, item]) => <div key={key}><dt>{key === 'metric_code' ? '指标' : key === 'observed_at' && (record.input_source === 'WEATHER_FORECAST' || record.source_type === 'WEATHER_FORECAST') ? '预测有效时间' : factLabels[key]}</dt><dd><Evidence value={item} metrics={metrics} depth={depth + 1} field={key} /></dd></div>)}</dl> : '暂无可展示的详细依据'
}

export default function AlertExplanationContent({ data }: { data: FarmResource }) {
  const risk = obj(data?.risk_assessment), summary = obj(data?.summary), forecast = data?.alert_type === 'FORECAST' || data?.source_type === 'WEATHER_FORECAST'
  const facts = data ? Object.fromEntries(Object.entries({ ...summary,
    current_value: summary.current_value ?? (data.alert_type === 'RULE' || forecast ? '查看条件计算结果' : '缺数据'),
    unit: summary.current_value == null ? undefined : summary.unit,
    threshold: data.alert_type === 'RULE' ? undefined : summary.threshold,
    status: risk.nature === 'INDIRECT_RISK' && data.status === 'RECOVERED' ? '触发条件已解除' : data.status, triggered_at: data.triggered_at,
    ...(forecast ? { issued_at: data.observed_at } : { observed_at: data.observed_at }),
    recovered_at: data.status === 'RECOVERED' ? data.recovered_at : undefined, rule_version: data.rule_version,
  }).filter(([, value]) => value !== undefined)) : {}
  const inferred = risk.nature === 'INDIRECT_RISK'
  const status = data.status === 'RECOVERED' ? '触发条件已解除' : data.status === 'RETIRED' ? '已停止监测' : data.status === 'ACTIVE' ? '预警中' : '状态待核对'
  return <div className={inferred ? 'alert-explanation-view is-inferred' : 'alert-explanation-view'}>
    <header className="risk-detail-heading">
      <div className="pond-alert-location" aria-label="预警位置"><strong>{str(data.location_label) || '塘口位置待核对'}</strong></div>
      {inferred && <span className="risk-status" data-state={str(data.status)}>{status}</span>}
      <h3>{alertLabel(str(data.type_label) || '预警原因', str(summary.metric_label))}</h3>
      {inferred && <span className="risk-kind">间接风险推断</span>}
    </header>
    {inferred && <section className="risk-interpretation" aria-label="风险分析">
      <div className="risk-reason"><h4>判断依据</h4><p>{str(risk.summary)}</p></div>
      <div className="risk-next-step"><svg viewBox="0 0 32 32" fill="none" aria-hidden="true"><path d="M16 3C12 10 6 15 6 21a10 10 0 0 0 20 0c0-6-6-11-10-18Z" stroke="currentColor" strokeWidth="1.5"/><path d="m12 21 3 3 6-7" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg><h4>建议复测</h4><p>{str(risk.recommendation)}</p></div>
      <p className="risk-limitation">{str(risk.limitation)}</p>
      {data.status === 'RECOVERED' && <p className="risk-recovery-note">风险触发条件已解除，不代表检测合格。</p>}
      <details className="risk-parameter-basis"><summary>阈值与持续时间依据</summary><p>{str(risk.basis) || '未保存'}</p></details>
    </section>}
    <div className={inferred ? 'risk-event-facts' : undefined}><Evidence value={facts} /></div>
    <details className="risk-evidence-section"><summary>当时条件判断</summary><Evidence value={data.condition_result} metrics={data.metric_options as RuleMetricOption[] ?? []} /></details>
    <details className="risk-evidence-section"><summary>当时采集与来源依据</summary><p>当时事件标题：{str(data.title) || '未保存'}</p><Evidence value={data.evidence} metrics={data.metric_options as RuleMetricOption[] ?? []} /></details>
  </div>
}
