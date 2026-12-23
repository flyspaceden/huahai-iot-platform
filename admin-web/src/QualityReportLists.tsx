// 报告详情里会变长的几节。报告是固定快照，内容一次给全：在网页里分页，默认顺序就是报告里的顺序。
// 报告 PDF 由后端按同一份快照出，不受这里翻到第几页、筛了什么影响。
import type { ReactNode } from 'react'
import { Button, ListFrame, ListPager, timeValue, useListView, type FilterSpec } from './design'
import type { QualityEvidence, QualityMonitoringChannel, QualityReportAlert, QualityStandardComparison } from './qualityReportTypes'

export const outcomeLabels: Record<string, string> = { PASS: '符合', FAIL: '不符合', INSUFFICIENT: '资料不足' }

/** 只翻页，不用找也不用筛的一节。 */
export function PagedRows<T>({ id, scope, label, unit, rows, children }: { id: string; scope: string; label: string; unit?: string; rows: readonly T[]; children: (rows: T[]) => ReactNode }) {
  const list = useListView(rows, { id, scope, size: 10 })
  return <div className="ds-list" ref={list.anchor}><div className="ds-list__body">{children(list.rows)}</div><ListPager list={list} label={label} unit={unit} /></div>
}

/** 逐日监测：按天翻页，同一天的分段不拆到两页。 */
export function DailyRows({ channel, scope }: { channel: QualityMonitoringChannel; scope: string }) {
  return <PagedRows id="quality.report.daily" scope={scope + '|' + channel.key} label={channel.label + '逐日监测'} unit="天" rows={channel.daily}>{days => <div className="quality-table-wrap"><table><thead><tr><th>日期</th><th>采样数</th><th>最低值（{channel.unit}）</th><th>最高值（{channel.unit}）</th><th>样本均值（{channel.unit}）</th></tr></thead><tbody>{days.flatMap(day => [<tr key={day.date}><td>{day.date}</td><td>{day.sample_count}</td><td>{day.minimum ?? '未能确认'}</td><td>{day.maximum ?? '未能确认'}</td><td>{day.mean ?? '未能确认'}</td></tr>, ...(day.periods || []).map((period, index) => <tr key={day.date + ':' + index}><td>{day.date} · {period.name}</td><td>{period.sample_count}</td><td>{period.minimum ?? '未能确认'}</td><td>{period.maximum ?? '未能确认'}</td><td>{period.mean ?? '未能确认'}</td></tr>)])}</tbody></table></div>}</PagedRows>
}

export function AlertRows({ items, scope, unitWord, instant }: { items: QualityReportAlert[]; scope: string; unitWord: string; instant: (value: string) => string }) {
  const list = useListView(items, {
    id: 'quality.report.alerts', scope, size: 10, natural: '报告里的顺序',
    text: item => [item.title, item.base_name, item.unit_name],
    filters: { severity: { all: '全部等级', label: '预警等级', of: item => item.severity, text: value => value === 'CRITICAL' ? '紧急' : value === 'WARNING' ? '预警' : '等级未提供' } },
    sorts: { triggered_at: { label: '触发时间', of: item => timeValue(item.triggered_at), first: 'desc' } },
  })
  return <ListFrame list={list} label="预警记录" search={'预警、' + unitWord} sortable><div className="quality-table-wrap"><table><thead><tr><th>基地 / {unitWord}</th><th>预警</th><th>等级</th><th>触发</th><th>恢复</th><th>记录区间</th></tr></thead><tbody>{list.rows.map(item => <tr key={item.event_id}><td>{item.base_name || '基地名称未提供'} / {item.unit_name || unitWord + '名称未提供'}</td><td>{item.title}{item.rule_version !== null && <div className="quality-note">规则第 {item.rule_version} 版</div>}</td><td><span className={'quality-state ' + (item.severity === 'CRITICAL' ? 'quality-state--danger' : 'quality-state--warning')}>{item.severity === 'CRITICAL' ? '紧急' : item.severity === 'WARNING' ? '预警' : '等级未提供'}</span></td><td>{item.triggered_at ? instant(item.triggered_at) : '触发时间未确认'}</td><td>{item.recovered_at ? instant(item.recovered_at) : '未记录恢复'}</td><td>{item.duration_state === 'RECORDED_INTERVAL' && item.duration_seconds !== null ? item.duration_seconds + ' 秒' : item.duration_state === 'OPEN' ? '尚无恢复记录' : '持续依据未确认'}</td></tr>)}</tbody></table></div></ListFrame>
}

/** 对照和检测结果：最常找的是“不符合”和“资料不足”，按结果筛，按项目名搜。 */
export function OutcomeRows<T>({ id, scope, label, rows, outcomeOf, text, children }: { id: string; scope: string; label: string; rows: readonly T[]; outcomeOf: (row: T) => QualityStandardComparison['outcome']; text: (row: T) => Array<string | null | undefined>; children: (rows: T[]) => ReactNode }) {
  const outcome: FilterSpec<T> = { all: '全部', label: label + '结果', kind: 'chips', of: outcomeOf, options: ['FAIL', 'INSUFFICIENT', 'PASS'].map(value => ({ value, label: outcomeLabels[value] })) }
  const list = useListView(rows, { id, scope, size: 10, text, filters: { outcome } })
  return <ListFrame list={list} label={label} unit="项" search="检测项目、样品编号">{children(list.rows)}</ListFrame>
}

const evidenceKinds: Record<string, string> = { PRODUCTION: '现场作业', INVENTORY: '领退料与分料', LAB: '检测资料', PHOTO: '照片', STAGE: '养殖阶段', BASELINE: '基线', WEATHER: '天气预报', WEATHER_OBSERVED: '气象实测', AGGREGATE: '本版汇总' }
/** 同一类依据的文字常常一样，左边的序号是它在报告里的第几条，筛选、翻页后不变。 */
export function EvidenceRows({ items, scope, onEvidence }: { items: QualityEvidence[]; scope: string; onEvidence: (evidence: QualityEvidence) => void }) {
  const list = useListView(items.map((evidence, index) => ({ evidence, number: index + 1 })), {
    id: 'quality.report.evidence', scope, text: row => [row.evidence.label],
    filters: { kind: { all: '全部类型', label: '依据类型', of: row => evidenceKinds[row.evidence.kind] ?? '其他' } },
  })
  return <ListFrame list={list} label="资料依据" search="依据名称"><ol className="quality-evidence">{list.rows.map(({ evidence, number }) => <li key={evidence.id} value={number}>{evidence.label}{evidence.can_open && evidence.path ? <Button variant="text" size="sm" onClick={() => onEvidence(evidence)}>查看原始依据</Button> : <span className="quality-note">（仅展示报告引用）</span>}</li>)}</ol></ListFrame>
}
