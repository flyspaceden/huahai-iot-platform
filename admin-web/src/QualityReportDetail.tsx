import Identifier from './Identifier'
import { useCallback, useEffect, useRef, useState } from 'react'
import type { FarmClient } from './api/farm'
import type { FarmPage } from './farmTypes'
import QualityFile from './QualityFile'
import { QualityReadStatus, useQualityRead } from './qualityReportRead'
import { validStandardAttachment, type QualityDetail, type QualityEvidence, type QualityJob, type QualityStandardComparison, type QualityVersion, type QualityBusinessLabels } from './qualityReportTypes'
import QualityWeatherObserved, { validWeatherObserved } from './QualityWeatherObserved'
import QualityReportComparison, { validPeriodComparison } from './QualityReportComparison'
import { timeZoneLabel } from './timeZoneLabel'
import { Button } from './design'
import { aiDenialText } from './aiMembership/aiMembership.api'

const validComparison = (item: QualityStandardComparison) => Boolean(item && typeof item.reason === 'string' && ['PASS', 'FAIL', 'INSUFFICIENT'].includes(item.outcome) && (item.source_evidence_state === undefined || ['INCOMPLETE', 'MANUALLY_VERIFIED'].includes(item.source_evidence_state)) && (item.source_attachment === undefined || validStandardAttachment(item.source_attachment) && item.clause_page !== null && Number.isSafeInteger(item.clause_page) && item.clause_page > 0 && item.clause_page <= item.source_attachment.page_count))
const count = (value: unknown) => Number.isSafeInteger(value) && Number(value) >= 0
const productionWeights = [
  ['stock_weight_kg', 'stock_known_weight_kg', 'stock_missing_weight_lines', '放养'],
  ['supplement_weight_kg', 'supplement_known_weight_kg', 'supplement_missing_weight_lines', '补苗'],
  ['mortality_weight_kg', 'mortality_known_weight_kg', 'mortality_missing_weight_lines', '死亡'],
  ['harvest_weight_kg', 'harvest_known_weight_kg', 'harvest_missing_weight_lines', '捕捞'],
] as const
function validProductionWeights(production: QualityVersion['summary']['production']) {
  const decimal = (value: unknown) => value === null || typeof value === 'string' && /^\d+(?:\.\d+)?$/.test(value)
  return productionWeights.every(([weightKey, knownKey, missingKey]) => {
    const weight = production[weightKey], known = production[knownKey], missing = production[missingKey]
    return weight === undefined && known === undefined && missing === undefined
      || decimal(weight) && decimal(known)
      && count(missing) && (!missing || weight === null) && (weight !== null || Boolean(missing) || known === null)
  }) && (production.supplement_count === undefined || decimal(production.supplement_count))
}
function productionWeightRows(production: QualityVersion['summary']['production'], labels?: QualityBusinessLabels) {
  return productionWeights.map(([weightKey, knownKey, missingKey, label]) => {
    const weight = production[weightKey], known = production[knownKey], missing = production[missingKey] ?? 0
    const action = weightKey === 'stock_weight_kg' ? labels?.stock : weightKey === 'supplement_weight_kg' ? labels?.supplement : weightKey === 'harvest_weight_kg' ? labels?.harvest : undefined
    return ['已记' + (action || label) + '重量（公斤）', weight === undefined ? '本版未统计' : weight !== null ? weight
      : missing ? '总量未知' + (known != null ? '；已记小计 ' + known : '') + '（' + missing + ' 条未记录重量）'
        : '本期无此类作业记录']
  })
}
function transferWeightRows(production: QualityVersion['summary']['production']) {
  return ([
    ['transfer_in_weight_kg', 'transfer_in_missing_weight_lines', '已记转入重量（公斤）'],
    ['transfer_out_weight_kg', 'transfer_out_missing_weight_lines', '已记转出重量（公斤）'],
  ] as const).flatMap(([weightKey, missingKey, label]) => {
    const weight = production[weightKey]
    const missing = production[missingKey] ?? 0
    return weight === undefined ? [] : [[label, (weight ?? '未记录') + (missing ? '（' + missing + ' 条未记录重量）' : '')]]
  })
}
const labKey = (row: { document_id?: string; document_version?: number; sample_id?: string }) => row.document_id + ':' + row.document_version + (row.sample_id ? ':' + row.sample_id : '')
const validSampleRef = (row: { document_id?: string; document_version?: number; sample_id?: string; sample_version?: number }) => Boolean(row && (row.sample_id === undefined && row.sample_version === undefined || typeof row.sample_id === 'string' && row.sample_id.length > 0 && typeof row.document_id === 'string' && count(row.document_version) && Number(row.document_version) > 0 && count(row.sample_version) && Number(row.sample_version) > 0))
const labelKeys = ['unit', 'units', 'species', 'stock', 'supplement', 'harvest', 'monitoring', 'monitoring_subject', 'whole_unit'] as const
const validBusinessLabels = (value: unknown) => {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false
  const labels = value as Record<string, unknown>
  return labelKeys.every(key => typeof labels[key] === 'string' && labels[key].trim().length > 0 && labels[key].length <= 64)
    && (labels.count_unit === null || typeof labels.count_unit === 'string' && labels.count_unit.trim().length > 0 && labels.count_unit.length <= 32)
}
const validDetail = (data: QualityDetail) => {
  if (!data?.report || typeof data.report.report_id !== 'string' || !data.permissions || data.report.awaiting_batch_completion !== undefined && typeof data.report.awaiting_batch_completion !== 'boolean') return false
  const version = data.version
  if (version === null) return true
  return Boolean(version?.status === 'FORMAL' && Number.isSafeInteger(version.version) && typeof version.asset_id === 'string' && version.summary?.production && version.summary.monitoring && version.summary.lab && version.summary.photos && version.summary.alerts
    && (version.summary.business_labels === undefined || validBusinessLabels(version.summary.business_labels))
    && (version.summary.comparison === undefined || validPeriodComparison(version.summary.comparison))
    && count(version.summary.production.records) && typeof version.summary.production.feeding_kg === 'string' && count(version.summary.monitoring.sample_count) && count(version.summary.monitoring.valid_samples) && count(version.summary.monitoring.excluded_samples)
    && validProductionWeights(version.summary.production)
    && (version.summary.alerts.items === undefined || Array.isArray(version.summary.alerts.items) && version.summary.alerts.items.every(item => typeof item.event_id === 'string' && typeof item.title === 'string' && typeof item.severity === 'string' && ['RECORDED_INTERVAL', 'OPEN', 'UNPROVEN'].includes(item.duration_state)))
    && (version.summary.weather === undefined || typeof version.summary.weather.basis === 'string' && validWeatherObserved(version.summary.weather.observed) && Array.isArray(version.summary.weather.issues) && version.summary.weather.issues.every(item => typeof item.message === 'string'))
    && (version.summary.inventory === undefined || typeof version.summary.inventory.basis === 'string' && ['company_direct_issue_kg', 'base_direct_issue_kg', 'allocated_kg', 'returned_kg', 'current_unused_kg'].every(key => { const value = version.summary.inventory![key as keyof typeof version.summary.inventory]; return value == null || typeof value === 'string' }))
    && (version.summary.context === undefined || Boolean(version.summary.context.stages && version.summary.context.baselines && typeof version.summary.context.stages.basis === 'string' && typeof version.summary.context.baselines.basis === 'string'))
    && (version.summary.lab.documents === undefined || Array.isArray(version.summary.lab.documents)) && Array.isArray(version.summary.lab.results)
    && (version.summary.lab.documents || []).every(validSampleRef) && new Set((version.summary.lab.documents || []).map(labKey)).size === (version.summary.lab.documents || []).length
    && (version.summary.lab.results || []).every(item => validSampleRef(item) && (!item.sample_id || (version.summary.lab.documents || []).some(sample => labKey(sample) === labKey(item))))
    && count(version.summary.lab.documents_count) && Array.isArray(version.summary.lab.results) && version.summary.lab.results.every(item => typeof item.name === 'string' && typeof item.reason === 'string' && ['PASS', 'FAIL', 'INSUFFICIENT'].includes(item.outcome) && (item.comparisons === undefined || Array.isArray(item.comparisons) && item.comparisons.every(validComparison)))
    && (version.summary.monitoring.standard_comparisons === undefined || Array.isArray(version.summary.monitoring.standard_comparisons) && version.summary.monitoring.standard_comparisons.every(validComparison))
    && Array.isArray(version.summary.monitoring.channels) && version.summary.monitoring.channels.every(item => typeof item.key === 'string' && typeof item.label === 'string' && Array.isArray(item.daily))
    && (version.summary.lab.documents === undefined || Array.isArray(version.summary.lab.documents) && version.summary.lab.documents.every(item => typeof item.document_id === 'string' && typeof item.title === 'string' && typeof item.scope_note === 'string' && ['INSTANT', 'DATE_ONLY', 'UNKNOWN'].includes(item.date_precision)))
    && (version.summary.limitations === undefined || Array.isArray(version.summary.limitations) && version.summary.limitations.every(item => typeof item.code === 'string' && typeof item.message === 'string'))
    && Array.isArray(version.summary.issues) && version.summary.issues.every(item => typeof item.message === 'string')
    && Array.isArray(version.evidence) && version.evidence.every(item => typeof item.id === 'string' && typeof item.label === 'string' && typeof item.can_open === 'boolean')
    && Array.isArray(version.narrative?.items) && version.narrative.items.every(item => typeof item.title === 'string' && typeof item.text === 'string'))
}
const validVersions = (data: FarmPage<QualityVersion>) => Boolean(data && Array.isArray(data.items) && typeof data.has_more === 'boolean' && (!data.has_more || typeof data.next_cursor === 'string' && data.next_cursor) && data.items.every(row => Number.isSafeInteger(row.version) && row.version >= 1))
const outcome: Record<string, string> = { PASS: '符合', FAIL: '不符合', INSUFFICIENT: '资料不足' }
function batchStateLabel(scope: QualityVersion['scope']) { if (scope?.batch_lifecycle_issue_state === 'CLOSURE_CONFLICT') return '结束依据冲突'; const labels: Record<string, string> = { PLANNED: '尚未开始', ACTIVE: '养殖中', COMPLETED: '已结束', CANCELLED: '已作废' }; return labels[scope?.batch_status || ''] || '未提供' }
function standardLabel(value: QualityStandardComparison) { return (value.standard_number || '标准编号未提供') + (Number.isSafeInteger(value.standard_version) ? ' / 第 ' + value.standard_version + ' 版' : ' / 版本未提供') + (value.clause_page == null ? '' : (value.source_evidence_state === 'INCOMPLETE' ? ' / 填报页码 ' : ' / 原文第 ') + value.clause_page + ' 页') }
function measured(value: string | null | undefined, unit: string | null | undefined) { return value == null ? '本版未记录' : value + (unit ? ' ' + unit : '（结果单位未记录）') }
function comparisonValue(value: QualityStandardComparison) { return value.value != null ? measured(value.value, value.unit) : value.minimum != null || value.maximum != null ? '最低 ' + measured(value.minimum, value.unit) + '；最高 ' + measured(value.maximum, value.unit) : '本版未记录检测值' }
function comparisonBounds(value: QualityStandardComparison) { const sides = [value.lower != null ? '不低于 ' + value.lower : '', value.upper != null ? '不高于 ' + value.upper : ''].filter(Boolean); return sides.length ? sides.join('；') + (value.standard_unit ? ' ' + value.standard_unit : '（条款单位未记录）') : '本版未记录上下限' }
function ComparisonOutcome({ value }: { value: QualityStandardComparison['outcome'] }) { return <span className={'quality-state' + (value === 'FAIL' ? ' quality-state--danger' : value === 'INSUFFICIENT' ? ' quality-state--warning' : '')}>{outcome[value] ?? '资料不足'}</span> }
function instant(value: string, zone: string) { try { return new Intl.DateTimeFormat('zh-CN', { timeZone: zone, dateStyle: 'medium', timeStyle: 'short', hour12: false }).format(new Date(value)) } catch { return '时间未确认' } }

export default function QualityReportDetail({ client, company, reportId, onBack, onEvidence, active = true }: { client: FarmClient; company: string; reportId: string; onBack: () => void; onEvidence: (evidence: QualityEvidence) => void; active?: boolean }) {
  const [pageVisible, setPageVisible] = useState(() => document.visibilityState !== 'hidden')
  useEffect(() => { const update = () => setPageVisible(document.visibilityState !== 'hidden'); document.addEventListener('visibilitychange', update); return () => document.removeEventListener('visibilitychange', update) }, [])
  const completedJob = useRef('')
  const evidenceDetails = useRef<HTMLDetailsElement>(null)
  const [selected, setSelected] = useState<number | null>(null), [historyOpen, setHistoryOpen] = useState(false), [cursor, setCursor] = useState(''), [previous, setPrevious] = useState<string[]>([])
  const base = client.organizationPath(company, '/quality-reports/' + encodeURIComponent(reportId))
  const detail = useQualityRead<QualityDetail>(client, active && pageVisible ? base + (selected === null ? '' : '/versions/' + selected) : null, validDetail, true)
  const history = useQualityRead<FarmPage<QualityVersion>>(client, active && pageVisible && historyOpen ? base + '/versions?limit=50' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '') : null, validVersions)
  const report = detail.data?.report, version = detail.data?.version
  const labels = version?.summary.business_labels, unitWord = labels?.unit || '塘口'
  const destination = unitWord === '塘口' ? '塘' : unitWord
  const countLabel = (label: string) => label + (labels?.count_unit ? '（' + labels.count_unit + '）' : '')
  const awaitingBatch = Boolean(selected === null && report?.report_type === 'BATCH' && report.awaiting_batch_completion)
  const waiting = Boolean(!awaitingBatch && selected === null && report && report.update_state !== 'FAILED' && (!version || report.pending_update || ['PENDING', 'RUNNING'].includes(report.update_state || '')))
  const jobId = waiting ? report?.current_job_id || report?.last_job_id : null
  const validateJob = useCallback((value: QualityJob) => Boolean(value && value.job_id === jobId && value.report_id === reportId && ['PENDING', 'RUNNING', 'SUCCEEDED', 'FAILED'].includes(value.status)), [jobId, reportId])
  const job = useQualityRead<QualityJob>(client, active && pageVisible && jobId && detail.data?.permissions.can_read ? client.organizationPath(company, '/quality-report-jobs/' + encodeURIComponent(jobId)) : null, validateJob)
  useEffect(() => {
    if (!active || !pageVisible || !waiting || detail.loading || detail.denied || job.loading || job.denied) return
    if (job.data?.status === 'FAILED') return
    const refresh = jobId && job.data?.status !== 'SUCCEEDED' ? job.reload : detail.reload
    const timer = window.setTimeout(refresh, 3000)
    return () => window.clearTimeout(timer)
  }, [active, pageVisible, waiting, detail.loading, detail.denied, job.loading, job.denied, jobId, job.data?.status, job.reload, detail.reload])
  useEffect(() => {
    if (!job.data) return
    if (['PENDING', 'RUNNING'].includes(job.data.status)) { completedJob.current = ''; return }
    const key = job.data.job_id + ':' + job.data.status
    if (completedJob.current !== key) { completedJob.current = key; detail.reload(); if (historyOpen) history.reload() }
  }, [job.data?.job_id, job.data?.status, detail.reload, historyOpen, history.reload])
  useEffect(() => {
    if (!active || !pageVisible || !awaitingBatch || detail.loading || detail.denied) return
    const timer = window.setTimeout(detail.reload, 30000)
    return () => window.clearTimeout(timer)
  }, [active, pageVisible, awaitingBatch, detail.loading, detail.denied, detail.data, detail.reload])
  const methodCodes = new Set(['COMPARISON_NOT_IMPLEMENTED', 'MIXED_BATCH_NOT_APPORTIONED', 'SYNTHETIC_DATA', 'WEATHER_OBSERVED_NOT_AGGREGATED'])
  const dataIssues = version?.summary.issues.filter(item => !methodCodes.has(item.code)) || []
  const methodIssues = [...(version?.summary.limitations || []), ...(version?.summary.issues || []), ...(version?.summary.weather?.issues || []), ...(version?.summary.weather?.observed_state === 'NOT_AGGREGATED' ? [{ code: 'WEATHER_OBSERVED_NOT_AGGREGATED', message: '气象站实测尚未合并到本报告。' }] : [])].filter((item, index, all) => (methodCodes.has(item.code) || version?.summary.limitations?.some(limit => limit.code === item.code)) && all.findIndex(other => other.code === item.code) === index)
  const failedResults = version?.summary.lab.results.filter(item => (item.sample_outcome || item.outcome) === 'FAIL') || []
  const failedSamples = version?.summary.lab.failed_sample_results ?? failedResults.length
  const hasFailure = failedResults.length > 0 || Boolean(version?.summary.monitoring.standard_comparisons?.some(item => item.outcome === 'FAIL'))
  const originals = detail.data?.permissions.can_read_standards ? [...new Map([
    ...(version?.summary.monitoring.standard_comparisons || []),
    ...(version?.summary.lab.results || []).flatMap(item => item.comparisons || []),
  ].filter(item => item.source_attachment).map(item => [
    item.standard_id + ':' + item.standard_version + ':' + item.source_attachment!.asset_id + ':' + item.clause_page, item,
  ])).entries()] : []
  const labSamples = new Map((version?.summary.lab.documents || []).map(sample => [labKey(sample), sample]))
  const sampleLabel = (item: { document_id?: string; document_version?: number; sample_id?: string }) => item.sample_id ? '样本 ' + (labSamples.get(labKey(item))?.sample_number || '编号未提供') : ''
  return <section className="quality-workspace quality-report-detail" aria-label="报告详情"><header><Button onClick={onBack}>返回报告列表</Button><Button onClick={detail.reload}>刷新报告</Button></header><QualityReadStatus {...detail} />{job.error && <p role="alert" className="quality-warning">{job.error}</p>}
    {report && !job.denied && <article className="quality-document">{(version?.summary.test_only === true || version?.test_only === true) && <div className="quality-test-banner" role="status">合成测试资料</div>}<h2>{version?.title || report.title}</h2><p className="quality-note">{version?.date_from || report.date_from} 至 {version?.date_to || report.date_to} · {timeZoneLabel(version?.time_zone || report.time_zone)}</p>{version && <p className="quality-note">记录统计至：{instant(version.time_to, version.time_zone)} · {timeZoneLabel(version.time_zone)}</p>}
      {awaitingBatch && <p role="status" className="quality-warning">仍在养殖，完整批次报告待再次结批。{version ? version.scope?.period_correction_only ? '本版仅更正原统计范围。' : '已有正式版本保留原统计范围。' : '尚未出具完整批次报告。'}{version && report.pending_update && <>{report.update_state === 'FAILED' ? '原统计期更正暂未完成，旧版仍可查看。' : '原统计期有资料待更新，旧版仍可查看。'}{report.update_error || ''}</>}</p>}{!awaitingBatch && (report.pending_update || report.update_state === 'FAILED') && <p role="status" className="quality-warning">{report.latest_version === null ? report.update_state === 'FAILED' ? '本次报告生成失败。' : report.update_state === 'RUNNING' ? '正在生成报告。' : '报告正在排队生成。' : report.update_state === 'FAILED' ? '有新资料，更新失败，原出具版本保留。' : '有新资料待更新，原出具版本保留。'}{report.update_error || ''}</p>}
      {!version ? <p role="status" className="quality-empty">{awaitingBatch ? '等待再次结批，期间可查看塘口时段报告。' : report.update_state === 'FAILED' ? '本次报告生成失败，尚无正式文件。' : '报告尚未出具。任务会在后台继续，可稍后刷新查看。'}</p> : <><div className="quality-meta"><span className="quality-state">系统正式版</span><span>第 {version.version} 版</span>{report.latest_version !== version.version && <><span className="quality-state quality-state--warning">已有新版</span><Button variant="text" size="sm" onClick={() => { setSelected(null); detail.reload() }}>查看最新版</Button></>}</div>
        {report.report_type === 'BATCH' && <p className="quality-note">本版批次状态：{batchStateLabel(version.scope)}{version.scope?.period_correction_only ? ' · 仅更正原统计范围，完整批次报告待再次结批。' : ''}</p>}
        <div className="quality-actions quality-evidence-action"><Button onClick={() => {
          const evidence = evidenceDetails.current
          if (!evidence) return
          const group = evidence.parentElement?.closest('details')
          if (group) group.open = true
          evidence.open = true
          evidence.querySelector('summary')?.focus()
        }}>查看资料依据</Button></div>
        <div className="quality-production-brief" aria-label="本期作业摘要"><span>作业 <strong>{version.summary.production.records}</strong> 笔</span><span>已记投喂 <strong>{version.summary.production.feeding_kg}</strong> 公斤</span>{version.summary.production.unreviewed_records > 0 && <span className="quality-brief-pending">待复核 <strong>{version.summary.production.unreviewed_records}</strong> 笔</span>}</div>{version.summary.production.statistics_scope === 'POND_CONTEXT_NOT_BATCH_ALLOCATION' && <p className="quality-note">来源塘共同作业，未分摊到本批次。</p>}
        <dl className="quality-facts"><div><dt>有效采样</dt><dd>{version.summary.monitoring.valid_samples} / {version.summary.monitoring.sample_count} 条</dd></div><div><dt>检测资料</dt><dd>{version.summary.lab.documents_count} 份</dd></div><div><dt>检测样本不符项</dt><dd className={failedSamples ? 'quality-fact-danger' : ''}>{failedSamples} 项</dd></div><div><dt>资料缺项与待核</dt><dd>{dataIssues.length} 项</dd></div></dl>
        <section className="quality-key-results" aria-label="主要结果">{version.summary.monitoring.valid_samples === 0 && <p className="quality-warning"><strong>本报告未汇集有效采样，暂不能判断{labels?.monitoring_subject === '水质' ? '水质状况' : labels?.monitoring_subject || '水质状况'}。</strong></p>}{failedSamples > 0 && <div className="quality-failure"><strong>检测样本中有 {failedSamples} 项不符合适用条款。</strong><ul>{failedResults.slice(0, 3).map((item, index) => <li key={index}>{item.name}：{item.sample_reason || item.reason}</li>)}</ul></div>}</section>
        <p className="quality-note">不符项为 0 不代表{labels?.whole_unit || '全塘'}或整批合格。</p>
        {detail.data?.permissions.can_read && <QualityFile key={version.report_id + ':' + version.version} client={client} company={company} assetId={version.asset_id} name={version.title + '-第' + version.version + '版.pdf'} label="查看报告 PDF" canView={detail.data.permissions.can_read} download={detail.data.permissions.can_download} />}
        <details className="quality-main-group" open={Boolean(version.summary.comparison) || version.summary.monitoring.valid_samples > 0 || Boolean(version.summary.alerts.items?.length)}><summary>{labels ? labels.monitoring + '与预警' : '监测与预警'}</summary>
        {version.summary.comparison && <QualityReportComparison key={version.report_id + ':' + version.version} value={version.summary.comparison} />}
        <details open={version.summary.monitoring.valid_samples > 0}><summary>{labels?.monitoring || '监测指标'}</summary>{version.summary.monitoring.channels.length ? version.summary.monitoring.channels.map(channel => <details key={channel.key}><summary>{channel.label} · {channel.valid_count} 条有效采样{channel.position_version === null ? ' · 位置版本未确认' : ' · 位置第 ' + channel.position_version + ' 版'}</summary><dl className="quality-facts"><div><dt>已采样最低值</dt><dd>{channel.minimum === null ? '未能确认' : channel.minimum + ' ' + channel.unit}</dd></div><div><dt>已采样最高值</dt><dd>{channel.maximum === null ? '未能确认' : channel.maximum + ' ' + channel.unit}</dd></div><div><dt>样本均值</dt><dd>{channel.mean === null ? '未能确认' : channel.mean + ' ' + channel.unit}</dd></div><div><dt>连续采样记录跨度</dt><dd>{channel.coverage_state === 'KNOWN' && channel.coverage_seconds !== null ? channel.coverage_seconds + ' 秒' : '未能确认'}</dd></div></dl><p className="quality-note">最长采样间隔：{channel.max_gap_seconds === null ? '未能确认' : channel.max_gap_seconds + ' 秒'}；排除 {channel.excluded_count} 条。</p><div className="quality-table-wrap"><table><thead><tr><th>日期</th><th>采样数</th><th>最低值（{channel.unit}）</th><th>最高值（{channel.unit}）</th><th>样本均值（{channel.unit}）</th></tr></thead><tbody>{channel.daily.flatMap(day => [<tr key={day.date}><td>{day.date}</td><td>{day.sample_count}</td><td>{day.minimum ?? '未能确认'}</td><td>{day.maximum ?? '未能确认'}</td><td>{day.mean ?? '未能确认'}</td></tr>, ...(day.periods || []).map((period, index) => <tr key={day.date + ':' + index}><td>{day.date} · {period.name}</td><td>{period.sample_count}</td><td>{period.minimum ?? '未能确认'}</td><td>{period.maximum ?? '未能确认'}</td><td>{period.mean ?? '未能确认'}</td></tr>)])}</tbody></table></div><details><summary>测点与位置依据</summary>{channel.coverage_basis && <p className="quality-note">{channel.coverage_basis}</p>}<dl className="farm-facts"><div><dt>测点编号</dt><dd><Identifier value={String(channel.point_id??'—')}/></dd></div><div><dt>通道编号</dt><dd><Identifier value={String(channel.channel_id??'—')}/></dd></div><div><dt>首次有效采样</dt><dd>{channel.first_at ? instant(channel.first_at, version.time_zone) : '未知'}</dd></div><div><dt>末次有效采样</dt><dd>{channel.last_at ? instant(channel.last_at, version.time_zone) : '未知'}</dd></div></dl></details></details>) : <p className="quality-note">本区间没有可确认归属的有效监测指标。</p>}</details>
        <details open={Boolean(version.summary.alerts.items?.length)}><summary>预警记录</summary>{version.summary.alerts.items?.length ? <><div className="quality-table-wrap"><table><thead><tr><th>基地 / {unitWord}</th><th>预警</th><th>等级</th><th>触发</th><th>恢复</th><th>记录区间</th></tr></thead><tbody>{version.summary.alerts.items.map(item => <tr key={item.event_id}><td>{item.base_name || '基地名称未提供'} / {item.unit_name || unitWord + '名称未提供'}</td><td>{item.title}{item.rule_version !== null && <div className="quality-note">规则第 {item.rule_version} 版</div>}</td><td><span className={'quality-state ' + (item.severity === 'CRITICAL' ? 'quality-state--danger' : 'quality-state--warning')}>{item.severity === 'CRITICAL' ? '紧急' : item.severity === 'WARNING' ? '预警' : '等级未提供'}</span></td><td>{item.triggered_at ? instant(item.triggered_at, version.time_zone) : '触发时间未确认'}</td><td>{item.recovered_at ? instant(item.recovered_at, version.time_zone) : '未记录恢复'}</td><td>{item.duration_state === 'RECORDED_INTERVAL' && item.duration_seconds !== null ? item.duration_seconds + ' 秒' : item.duration_state === 'OPEN' ? '尚无恢复记录' : '持续依据未确认'}</td></tr>)}</tbody></table></div><p className="quality-note">记录区间不代表实测连续超限时长。</p></> : <p className="quality-note">{version.summary.alerts.count === 0 ? '本范围没有已记录的预警。' : '本版本未提供预警条目。'}</p>}</details>
        {version.summary.weather && <details><summary>天气背景</summary><p className="quality-note">{version.summary.weather.basis}</p><dl className="quality-facts"><div><dt>已保存预报批数</dt><dd>{version.summary.weather.forecast_batches ?? '未知'}</dd></div><div><dt>预报时点数</dt><dd>{version.summary.weather.forecast_points ?? '未知'}</dd></div><div><dt>预报最低气温</dt><dd>{version.summary.weather.temperature_min_c === null ? '未知' : version.summary.weather.temperature_min_c + ' ℃'}</dd></div><div><dt>预报最高气温</dt><dd>{version.summary.weather.temperature_max_c === null ? '未知' : version.summary.weather.temperature_max_c + ' ℃'}</dd></div></dl>{version.summary.weather.state === 'NO_SAVED_FORECAST' && <p>没有已保存的历史预报。</p>}<QualityWeatherObserved observed={version.summary.weather.observed} />{version.summary.weather.invalid_fields > 0 && <p className="quality-note">有 {version.summary.weather.invalid_fields} 项预报字段未能使用。</p>}{version.summary.weather.issues.filter(item => !methodCodes.has(item.code)).map((item, index) => <p className="quality-warning" key={item.code + index}>{item.message}</p>)}</details>}
        </details>
        <details className="quality-main-group"><summary>生产与饲料</summary>
        <details open><summary>生产与投入</summary>{version.summary.production.statistics_scope === 'POND_CONTEXT_NOT_BATCH_ALLOCATION' && <p className="quality-note">以下为来源所经{unitWord}的共同养殖资料，未分摊到本批次。</p>}<div className="quality-table-wrap"><table><tbody>{([
          ['生产记录', version.summary.production.records + ' 笔'], ['已记投喂', version.summary.production.feeding_kg + ' 公斤'], [countLabel('已记' + (labels?.stock || '放养') + '数量'), version.summary.production.stock_count ?? (version.summary.production.stock_weight_kg === undefined ? '未提供' : '未知')], [countLabel('已记' + (labels?.supplement || '补苗') + '数量'), version.summary.production.supplement_count === undefined ? '本版未统计' : version.summary.production.supplement_count ?? '未知'], [countLabel('已记死亡数量'), version.summary.production.mortality_count ?? (version.summary.production.mortality_weight_kg === undefined ? '未提供' : '未知')], [countLabel((labels?.harvest || '捕捞') + '登记数量'), version.summary.production.harvest_count ?? (version.summary.production.harvest_weight_kg === undefined ? '未提供' : '未知')], ...productionWeightRows(version.summary.production, labels), [countLabel('已记转入数量'), version.summary.production.transfer_in_count ?? (version.summary.production.transfer_in_weight_kg === undefined ? '未提供' : '未知')], [countLabel('已记转出数量'), version.summary.production.transfer_out_count ?? (version.summary.production.transfer_out_weight_kg === undefined ? '未提供' : '未知')], ...transferWeightRows(version.summary.production), ['含估算的记录', version.summary.production.estimated_records + ' 笔'], ['尚未复核', version.summary.production.unreviewed_records + ' 笔'],
        ]).map(([name, value]) => <tr key={name}><th scope="row">{name}</th><td>{value}</td></tr>)}</tbody></table></div></details>
        {version.summary.inventory && <details><summary>饲料领用与退料</summary><p className="quality-note">{version.summary.inventory.basis}</p><div className="quality-table-wrap"><table><thead><tr><th>期间流水</th><th>公斤</th></tr></thead><tbody>{([['company_direct_issue_kg', '公司仓直接领到' + destination], ['base_direct_issue_kg', '基地仓直接领到' + destination], ['allocated_kg', '管理组分到' + destination], ['returned_kg', '退料'], ['current_unused_kg', '期末未用量']] as const).map(([key, label]) => <tr key={key}><th scope="row">{label}</th><td>{version.summary.inventory![key] ?? (key === 'current_unused_kg' ? '本报告未汇集' : '未知')}</td></tr>)}</tbody></table></div></details>}
        </details>
        <details className="quality-main-group" open={hasFailure}><summary>检测结果</summary>
        {(version.summary.lab.documents || []).length > 0 && <details open={hasFailure}><summary>检测样本</summary>{version.summary.lab.documents!.map(sample => <section key={labKey(sample)} className="quality-sample"><h3>{sample.title} · 第 {sample.document_version} 版</h3><dl className="farm-facts"><div><dt>检测机构</dt><dd>{sample.institution || '未提供'}</dd></div><div><dt>报告编号</dt><dd><Identifier value={String(sample.report_number || '未提供')} /></dd></div><div><dt>样品编号</dt><dd><Identifier value={String(sample.sample_number || '未提供')} /></dd></div><div><dt>样品基质</dt><dd>{sample.sample_matrix || '未提供'}</dd></div><div><dt>检测{labels?.species || '鱼种'}</dt><dd>{sample.species_name || '未提供'}</dd></div><div><dt>采样时间</dt><dd>{sample.date_precision === 'DATE_ONLY' ? sample.sample_date || '未知' : sample.date_precision === 'INSTANT' && sample.sampled_at && sample.sampling_timezone ? instant(sample.sampled_at, sample.sampling_timezone) + ' · ' + timeZoneLabel(sample.sampling_timezone) : sample.date_precision === 'INSTANT' && sample.sampled_at ? sample.sampled_at + ' · 时区未确认' : '未知'}</dd></div></dl><p className="quality-note">{sample.scope_note}</p></section>)}</details>}
        <details open={hasFailure}><summary>标准对照</summary>{(version.summary.monitoring.standard_comparisons || []).length > 0 && <div className="quality-table-wrap"><table><caption>水体标准逐项对照</caption><thead><tr><th>指标 / 测点分段</th><th>标准条款</th><th>已采样记录值</th><th>条款界限</th><th>结果与依据</th></tr></thead><tbody>{version.summary.monitoring.standard_comparisons!.map((item, index) => <tr key={index}><td>{item.label}（{item.unit}）<br /><code>{item.channel_key}</code></td><td>{standardLabel(item)}</td><td>{comparisonValue(item)}</td><td>{comparisonBounds(item)}</td><td><ComparisonOutcome value={item.outcome} /><div>{item.reason}</div></td></tr>)}</tbody></table></div>}{version.summary.lab.results.length > 0 && <><div className="quality-table-wrap"><table><caption>产品检测结果</caption><thead><tr><th>检测项目</th><th>机构原文</th><th>登记单位</th><th>样本对照 / 报告范围</th><th>依据</th></tr></thead><tbody>{version.summary.lab.results.map((item, index) => <tr key={index}><td>{item.name}{item.sample_id && <div className="quality-note">{sampleLabel(item)}</div>}</td><td>{item.raw_result || '未提供'}</td><td>{item.unit || '本版未记录'}</td><td><ComparisonOutcome value={item.sample_outcome || item.outcome} />{item.subject_scope === 'POND_CONTEXT_SAMPLE' && <p className="quality-note">报告范围：{outcome[item.outcome]}</p>}</td><td>{item.sample_reason || item.reason}{item.scope_note && <p className="quality-note">{item.scope_note}</p>}</td></tr>)}</tbody></table></div>{version.summary.lab.results.some(item => (item.comparisons || []).length > 0) && <div className="quality-table-wrap"><table><caption>{version.summary.lab.results.some(item => (item.comparisons || []).some(comparison => comparison.source_evidence_state === 'INCOMPLETE')) ? '录入的对照条款' : '产品全部适用条款'}</caption><thead><tr><th>检测项目</th><th>标准条款</th><th>记录值</th><th>条款界限</th><th>结果与依据</th></tr></thead><tbody>{version.summary.lab.results.flatMap((item, itemIndex) => (item.comparisons || []).map((comparison, index) => <tr key={itemIndex + ':' + index}><td>{item.name}{item.sample_id && <div className="quality-note">{sampleLabel(item)}</div>}</td><td>{standardLabel(comparison)}</td><td>{comparisonValue(comparison)}</td><td>{comparisonBounds(comparison)}</td><td><ComparisonOutcome value={comparison.outcome} /><div>{comparison.reason}</div></td></tr>))}</tbody></table></div>}</>}{!version.summary.lab.results.length && !(version.summary.monitoring.standard_comparisons || []).length && <p className="quality-note">本区间没有可对照的检测结果或已核条款。</p>}
        {originals.length > 0 && <details><summary>标准原文</summary>{originals.map(([key, item]) => <QualityFile key={key} client={client} company={company} assetId={item.source_attachment!.asset_id} name={standardLabel(item)} label={'查看 ' + standardLabel(item)} page={item.clause_page ?? undefined} />)}</details>}
        </details>
        </details>
      </>}
      <details className="quality-main-group"><summary>资料与版本</summary>
      {version && <>
        <details><summary>综合解读</summary>{version.narrative.items.length > 0 && <div className="quality-interpretation" aria-label="综合解读">{version.narrative.items.map((item, index) => <p key={index}>{item.text}</p>)}</div>}{Boolean(version.narrative.evidence?.length) && <details><summary>汇总引用</summary><dl className="farm-facts">{version.narrative.evidence!.map(item => <div key={item.id}><dt>{item.label}</dt><dd>{item.value === null || item.value === undefined ? '未知' : typeof item.value === 'string' || typeof item.value === 'number' ? String(item.value) : '详见本版汇总'}{item.unit ? ' ' + item.unit : ''}</dd></div>)}</dl></details>}{version.narrative.state !== 'READY' && <p role="status" className="quality-note">{aiDenialText(version.narrative.error_code) || version.narrative.reason || (version.narrative.state === 'NO_DATA' ? '缺少核心资料，本版未生成综合解读。' : '综合解读暂不可用，统计结果和正式报告仍可查看。')}</p>}</details>
        {dataIssues.length > 0 && <details><summary>资料缺项与待核</summary><ul className="quality-findings">{dataIssues.map((item, index) => <li key={item.code + index}>{item.message}</li>)}</ul></details>}
        {methodIssues.length > 0 && <details><summary>报告方法</summary>{methodIssues.map((item, index) => <p className="quality-note" key={item.code + index}>{item.message}</p>)}</details>}
        {version.summary.context && <details><summary>阶段与基线资料</summary><p className="quality-note">{version.summary.context.stages.basis}</p><div className="quality-table-wrap"><table><caption>阶段资料</caption><tbody>{([['changes', '阶段变化记录'], ['date_only_changes', '仅知日期'], ['later_recorded_changes', '后补记录'], ['unknown_standard_changes', '标准未明确']] as const).map(([key, label]) => <tr key={key}><th scope="row">{label}</th><td>{version.summary.context!.stages[key] ?? '未知'}</td></tr>)}</tbody></table></div><p className="quality-note">{version.summary.context.baselines.basis}</p><div className="quality-table-wrap"><table><caption>基线资料</caption><tbody>{([['versions', '引用版本'], ['reconfirm_required', '需要重新确认'], ['unknown', '依据未明'], ['reference_only', '仅供参考']] as const).map(([key, label]) => <tr key={key}><th scope="row">{label}</th><td>{version.summary.context!.baselines[key] ?? '未知'}</td></tr>)}</tbody></table></div></details>}
        <details><summary>照片与采样</summary><dl className="quality-facts"><div><dt>区间照片</dt><dd>{version.summary.photos.count} 张</dd></div><div><dt>拍摄日期未知</dt><dd>{version.summary.photos.unknown_date_count} 张</dd></div><div><dt>已记录预警</dt><dd>{version.summary.alerts.count} 次</dd></div><div><dt>未计入有效统计的采样</dt><dd>{version.summary.monitoring.excluded_samples} 条</dd></div></dl></details>
        <details ref={evidenceDetails}><summary>资料依据</summary>{version.evidence.length ? <ul className="quality-evidence">{version.evidence.map(evidence => <li key={evidence.id}>{evidence.label}{evidence.can_open && evidence.path ? <Button variant="text" size="sm" onClick={() => onEvidence(evidence)}>查看原始依据</Button> : <span className="quality-note">（仅展示报告引用）</span>}</li>)}</ul> : <p className="quality-note">此版本没有单独的资料索引。</p>}</details>
        <details><summary>出具与追溯</summary><dl className="farm-facts"><div><dt>统计区间末界（原始值）</dt><dd>{version.time_to}</dd></div><div><dt>资料截止</dt><dd>{instant(version.data_cutoff_at, version.time_zone)}</dd></div><div><dt>出具时间</dt><dd>{instant(version.created_at, version.time_zone)}</dd></div><div><dt>报告编号</dt><dd><Identifier value={String(report.report_id ?? '未提供')} /></dd></div><div><dt>源清单校验值</dt><dd><Identifier value={String(version.sources_sha256 ?? '未提供')} /></dd></div><div><dt>PDF 校验值</dt><dd><Identifier value={String(version.pdf_sha256 ?? '未提供')} /></dd></div></dl></details>
      </>}
      <details onToggle={event => setHistoryOpen(event.currentTarget.open)}><summary>版本历史</summary>{historyOpen && <><QualityReadStatus {...history} />{history.data && <><ul className="quality-list">{history.data.items.map(item => <li key={item.version}><div className="quality-list-row"><strong>第 {item.version} 版</strong><Button onClick={() => setSelected(item.version)}>阅读第 {item.version} 版</Button></div></li>)}</ul><div className="quality-pagination">{previous.length > 0 && <Button onClick={() => { setCursor(previous.at(-1) ?? ''); setPrevious(items => items.slice(0, -1)) }}>上一页版本</Button>}{history.data.has_more && <Button onClick={() => { setPrevious(items => [...items, cursor]); setCursor(history.data!.next_cursor!) }}>下一页版本</Button>}</div></>}</>}</details>      </details>
    </article>}
  </section>
}
