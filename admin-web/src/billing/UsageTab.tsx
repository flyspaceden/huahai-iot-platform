import { useEffect, useMemo, useState } from 'react'
import { Button, ErrorState, KPI, KPIGrid, Loading, Pill, Segmented, Select, Table, TextField, Toolbar, type SelectOption, type TableColumn } from '../design'
import {
  FEATURE_FALLBACK, GROUP_TITLE, MAX_RANGE_DAYS, OUTCOME_TEXT, billingErrorText, daySpan, fetchUsageRecords, fetchUsageSummary, formatMicro,
  groupUsage, recordUnpriced, shanghaiDay, shiftDay, toMicro, usageCsv, usageTotals,
  type FeaturesData, type GroupMode, type ModelsData, type UsageFilter, type UsageGroupRow, type UsageLabels, type UsageRecord, type UsageSummary,
} from './billing.api'

const GROUP_OPTIONS = (['company', 'feature', 'model', 'day'] as const).map(value => ({ value, label: GROUP_TITLE[value] }))
const RECORDS_PAGE = 50
const count = (value: number) => value.toLocaleString('en-US')
const tokens = (value: number | null | undefined) => value == null ? '—' : count(value)
const when = (at: string | null | undefined) => at && Number.isFinite(Date.parse(at))
  ? new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(at))
  : '—'

/** 公司 / 功能 / 模型编号 → 显示名。公司为空是平台自己的调用；换不出名字的显示编号。 */
function useLabels(companyNames: ReadonlyMap<string, string>, models: ModelsData | null, features: FeaturesData | null): UsageLabels {
  return useMemo(() => {
    const featureNames = new Map(features?.items.map(item => [item.feature_code, item.name]) ?? [])
    const modelNames = new Map(models?.items.map(item => [item.model_code, item.display_name]) ?? [])
    return {
      company: id => id == null || id === '' ? '平台' : companyNames.get(id) ?? id,
      feature: code => featureNames.get(code) || FEATURE_FALLBACK[code] || code,
      model: code => modelNames.get(code) || code,
    }
  }, [companyNames, models, features])
}

function downloadCsv(text: string, name: string) {
  const url = URL.createObjectURL(new Blob(['﻿' + text], { type: 'text/csv;charset=utf-8' }))
  const link = document.createElement('a')
  link.href = url
  link.download = name
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(url), 0)
}

/** 最近的调用逐条列出（按时间倒序，可继续往前加载）。 */
function UsageRecords({ filter, labels }: { filter: UsageFilter; labels: UsageLabels }) {
  const [items, setItems] = useState<UsageRecord[] | null>(null)
  const [next, setNext] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(false)
  const [attempt, setAttempt] = useState(0)
  useEffect(() => {
    let alive = true
    setItems(null); setNext(null); setError(''); setLoading(true)
    fetchUsageRecords({ ...filter, limit: RECORDS_PAGE })
      .then(page => { if (alive) { setItems(page.items); setNext(page.next_before) } })
      .catch(reason => { if (alive) setError(billingErrorText(reason)) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
  }, [filter, attempt])
  async function more() {
    if (!next || loading) return
    setLoading(true); setError('')
    try {
      const page = await fetchUsageRecords({ ...filter, limit: RECORDS_PAGE, before: next })
      setItems(prior => [...(prior ?? []), ...page.items]); setNext(page.next_before)
    } catch (reason) {
      setError(billingErrorText(reason))
    } finally {
      setLoading(false)
    }
  }
  if (!items) return error ? <ErrorState compact message={error} onRetry={() => setAttempt(value => value + 1)} /> : <Loading compact label="正在读取明细…" />
  const columns: TableColumn<UsageRecord>[] = [
    { key: 'at', title: '时间', width: 120, render: row => when(row.occurred_at ?? row.created_at) },
    { key: 'tenant_id', title: '公司', minWidth: 140, truncate: true, render: row => labels.company(row.tenant_id) },
    { key: 'feature_code', title: '功能', minWidth: 160, truncate: true, render: row => labels.feature(row.feature_code) },
    { key: 'model_code', title: '模型', minWidth: 140, truncate: true, render: row => labels.model(row.model_code) },
    { key: 'outcome', title: '结果', width: 120, render: row => <Pill tone={row.outcome === 'SUCCEEDED' ? 'ok' : row.outcome === 'FAILED' ? 'crit' : 'warn'}>{OUTCOME_TEXT[row.outcome] ?? row.outcome}</Pill> },
    { key: 'tokens', title: '输入 / 输出 token', width: 160, align: 'right', render: row => `${tokens(row.input_tokens)} / ${tokens(row.output_tokens)}` },
    { key: 'cost_yuan', title: '成本（元）', width: 120, align: 'right', render: row => row.cost_yuan != null ? formatMicro(toMicro(row.cost_yuan), 6) : recordUnpriced(row) ? '未登记成本' : '—' },
    { key: 'ponds', title: '涉及几口塘', width: 110, align: 'right', render: row => row.object_ids?.length ?? 0 },
  ]
  return (
    <div className="billing-stack">
      <Table columns={columns} rows={items} rowKey="usage_id" caption="调用明细" emptyText="这段时间没有调用记录。" />
      {error && <p className="billing-error" role="alert">{error}</p>}
      {next && <div><Button size="sm" loading={loading} onClick={() => void more()}>加载更早的</Button></div>}
    </div>
  )
}

export default function UsageTab({ companyNames, models, features, onGoModels }: { companyNames: ReadonlyMap<string, string>; models: ModelsData | null; features: FeaturesData | null; onGoModels: () => void }) {
  const today = shanghaiDay()
  const [from, setFrom] = useState(() => shiftDay(today, -7))
  const [to, setTo] = useState(today)
  const [tenant, setTenant] = useState('')
  const [feature, setFeature] = useState('')
  const [model, setModel] = useState('')
  const [mode, setMode] = useState<GroupMode>('company')
  const [summary, setSummary] = useState<UsageSummary | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [showRecords, setShowRecords] = useState(false)
  const labels = useLabels(companyNames, models, features)

  const rangeProblem = !/^\d{4}-\d{2}-\d{2}$/.test(from) || !/^\d{4}-\d{2}-\d{2}$/.test(to) ? '请选择开始和结束日期。'
    : from > to ? '开始日期不能晚于结束日期。'
      : daySpan(from, to) > MAX_RANGE_DAYS ? `一次最多查 ${MAX_RANGE_DAYS} 天，请缩小日期范围。` : ''
  const filter = useMemo<UsageFilter>(() => ({ from, to, tenant_id: tenant || undefined, feature: feature || undefined, model: model || undefined }), [from, to, tenant, feature, model])

  useEffect(() => {
    if (rangeProblem) return
    let alive = true
    setSummary(null); setError('')
    fetchUsageSummary(filter)
      .then(data => { if (alive) setSummary(data) })
      .catch(reason => { if (alive) setError(billingErrorText(reason)) })
    return () => { alive = false }
  }, [filter, rangeProblem, attempt])

  const companyOptions: SelectOption[] = useMemo(() => [{ value: '', label: '全部' },
    ...[...companyNames].sort((a, b) => a[1].localeCompare(b[1], 'zh')).map(([value, label]) => ({ value, label }))], [companyNames])
  const featureOptions: SelectOption[] = useMemo(() => {
    const codes = features?.items.map(item => item.feature_code) ?? Object.keys(FEATURE_FALLBACK)
    return [{ value: '', label: '全部' }, ...codes.map(code => ({ value: code, label: labels.feature(code) }))]
  }, [features, labels])
  const modelOptions: SelectOption[] = useMemo(() => {
    const codes = [...new Set([...(models?.items.map(item => item.model_code) ?? []), ...(models?.unregistered.map(item => item.model_code) ?? [])])]
    return [{ value: '', label: '全部' }, ...codes.map(code => ({ value: code, label: labels.model(code) }))]
  }, [models, labels])

  const grouped = useMemo(() => summary ? groupUsage(summary.rows, mode, labels) : [], [summary, mode, labels])
  const totals = useMemo(() => summary ? usageTotals(summary) : null, [summary])
  const columns: TableColumn<UsageGroupRow>[] = [
    { key: 'label', title: GROUP_TITLE[mode], minWidth: 180, truncate: true },
    { key: 'calls', title: '调用次数', width: 100, align: 'right', render: row => count(row.calls) },
    { key: 'succeeded', title: '成功', width: 90, align: 'right', render: row => count(row.succeeded) },
    { key: 'notSucceeded', title: '未成功', width: 90, align: 'right', render: row => count(row.notSucceeded) },
    { key: 'inputTokens', title: '输入 token', width: 130, align: 'right', render: row => count(row.inputTokens) },
    { key: 'outputTokens', title: '输出 token', width: 130, align: 'right', render: row => count(row.outputTokens) },
    { key: 'costMicro', title: '成本（元）', width: 170, align: 'right', render: row => row.unpricedCalls > 0
      ? <span title={`另有 ${count(row.unpricedCalls)} 次调用的模型没有登记成本，没算进来`}>{formatMicro(row.costMicro)}<span className="billing-muted">{` · ${count(row.unpricedCalls)} 次未登记`}</span></span>
      : formatMicro(row.costMicro) },
  ]

  return (
    <div className="billing-stack">
      <Toolbar label="筛选条件" end={<Button disabled={!grouped.length} onClick={() => downloadCsv(usageCsv(grouped, GROUP_TITLE[mode]), `ai-usage-${from}-${to}.csv`)}>导出</Button>}>
        <TextField label="开始日期" type="date" value={from} max={to || undefined} onChange={event => setFrom(event.target.value)} />
        <TextField label="结束日期" type="date" value={to} min={from || undefined} onChange={event => setTo(event.target.value)} />
        <Select label="公司" options={companyOptions} value={tenant} onChange={event => setTenant(event.target.value)} />
        <Select label="功能" options={featureOptions} value={feature} onChange={event => setFeature(event.target.value)} />
        <Select label="模型" options={modelOptions} value={model} onChange={event => setModel(event.target.value)} />
      </Toolbar>
      {rangeProblem ? <p className="billing-error" role="alert">{rangeProblem}</p>
        : error ? <ErrorState title="用量读取失败" message={error} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" />
          : !summary || !totals ? <Loading label="正在读取用量…" />
            : <>
              <KPIGrid>
                <KPI label="合计成本" value={`¥${formatMicro(totals.costMicro)}`} />
                <KPI label="调用次数" value={count(totals.calls)} unit="次" />
                <KPI label="未成功的成本" value={`¥${formatMicro(totals.notSucceededMicro)}`} hint="结果未采用、失败、结果不明的调用" />
                <KPI label="平台承担" value={`¥${formatMicro(totals.platformMicro)}`} />
              </KPIGrid>
              {summary.truncated && <p className="billing-warn" role="status"><span aria-hidden="true">⚠ </span><span>数据太多，请缩小日期范围</span></p>}
              {totals.unpricedCalls > 0 && <p className="billing-warn" role="status"><span aria-hidden="true">⚠ </span><span>{`有 ${count(totals.unpricedCalls)} 次调用的模型没有登记成本，没算进合计`}</span>
                <Button size="sm" variant="text" onClick={onGoModels}>去“模型成本”</Button></p>}
              {totals.unreportedCalls > 0 && <p className="billing-warn" role="status"><span aria-hidden="true">⚠ </span><span>{`有 ${count(totals.unreportedCalls)} 次调用已放行但没有回报用量`}</span></p>}
              <div className="billing-group-mode"><span className="billing-muted" aria-hidden="true">汇总方式</span><Segmented label="汇总方式" options={GROUP_OPTIONS} value={mode} onChange={value => setMode(value as GroupMode)} /></div>
              <Table columns={columns} rows={grouped} rowKey="key" caption={`按${GROUP_TITLE[mode]}汇总`} emptyText="这段时间没有调用记录。" />
              <div><Button size="sm" aria-expanded={showRecords} onClick={() => setShowRecords(value => !value)}>{showRecords ? '收起明细' : '查看明细'}</Button></div>
              {showRecords && <UsageRecords filter={filter} labels={labels} />}
            </>}
    </div>
  )
}
