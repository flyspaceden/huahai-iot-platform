// 识别记录：筛选 + 表格 + 加载更多，点行打开详情抽屉。范围选择只看 config.caps.review。
import { useEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Pill, Select, Table, TextField, Toolbar, type TableColumn, type Tone } from '../design'
import { KbJobDrawer, kbLocalTime } from './KbJobDrawer'
import { kbErrorMessage, type KbApi, type KbCandidate, type KbConfig, type KbJob, type KbJobFilters, type KbJobState } from './kbRecognition.api'

const PAGE_SIZE = 20
const STATE_OPTIONS: Array<{ value: KbJobState; label: string }> = [
  { value: 'QUEUED', label: '排队中' },
  { value: 'RUNNING', label: '识别中' },
  { value: 'SUCCEEDED', label: '已完成' },
  { value: 'FAILED_BEFORE_ATTEMPT', label: '识别失败' },
  { value: 'UNKNOWN', label: '结果未知' },
  { value: 'INVALID_RESULT', label: '识别失败（结果不合格）' },
]
const STATE_TONE: Record<KbJobState, Tone> = { QUEUED: 'info', RUNNING: 'info', SUCCEEDED: 'ok', FAILED_BEFORE_ATTEMPT: 'crit', UNKNOWN: 'warn', INVALID_RESULT: 'crit' }
const ORIGIN_TEXT = { MINIAPP: '小程序', ADMIN_WEB: '电脑后台' } as const

type Filters = { scope: 'mine' | 'all'; species_key: string; state: string; reviewed: string; unit_id: string; from: string; to: string }
const defaultFilters = (): Filters => ({ scope: 'all', species_key: '', state: '', reviewed: '', unit_id: '', from: '', to: '' })
const isDefault = (f: Filters) => f.scope === 'all' && !f.species_key && !f.state && !f.reviewed && !f.unit_id && !f.from && !f.to

function toQuery(f: Filters, canAll: boolean, cursor?: string): KbJobFilters {
  const query: KbJobFilters = { scope: canAll ? f.scope : 'mine' }
  if (f.species_key) query.species_key = f.species_key
  if (f.state) query.state = f.state as KbJobState
  if (f.reviewed) query.reviewed = f.reviewed as 'yes' | 'no'
  if (f.unit_id) query.unit_id = f.unit_id
  if (f.from) query.from = f.from
  if (f.to) query.to = f.to
  if (cursor) query.cursor = cursor
  query.limit = PAGE_SIZE
  return query
}

function aiSummary(job: KbJob): string {
  const result = job.result
  if (!result) return '—'
  if (result.outcome === 'CANDIDATES' && result.candidates[0]) return `${result.candidates[0].name} · ${result.candidates[0].likelihood_label}`
  if (result.outcome === 'NO_MATCH') return '库里没有匹配的'
  if (result.outcome === 'UNCLEAR') return '照片看不清'
  return '—'
}

export function KbRecords({ api, client, company, config, units, retryAllowed, refreshKey, updatedJob, onRetried, onOpenEntry }: {
  api: KbApi; client: FarmClient; company: string; config: KbConfig; units: Array<{ unit_id: string; name: string }>
  retryAllowed: boolean; refreshKey: number; updatedJob: KbJob | null; onRetried: (job: KbJob) => void; onOpenEntry: (c: KbCandidate) => void
}) {
  const canAll = config.caps.review
  const [draft, setDraft] = useState<Filters>(defaultFilters)
  const [applied, setApplied] = useState<Filters>(defaultFilters)
  const [dateError, setDateError] = useState('')
  const [nonce, setNonce] = useState(0)
  const [rows, setRows] = useState<KbJob[]>([])
  const [status, setStatus] = useState<'loading' | 'error' | 'ready'>('loading')
  const [error, setError] = useState('')
  const [cursor, setCursor] = useState<string | null>(null)
  const [moreBusy, setMoreBusy] = useState(false)
  const [moreError, setMoreError] = useState('')
  const [openId, setOpenId] = useState<string | null>(null)
  const listRef = useRef<AbortController | null>(null)
  const appliedRef = useRef(applied)
  appliedRef.current = applied

  // 筛选、刷新号、公司变化：从第一页重读
  useEffect(() => {
    listRef.current?.abort()
    const abort = new AbortController()
    listRef.current = abort
    setStatus('loading'); setMoreBusy(false); setMoreError('')
    api.listJobs(toQuery(applied, canAll), abort.signal).then(page => {
      if (abort.signal.aborted) return
      setRows(page.items); setCursor(page.next_cursor); setStatus('ready')
    }, reason => {
      if (abort.signal.aborted) return
      setError(kbErrorMessage(reason)); setStatus('error')
    })
    return () => abort.abort()
  }, [api, applied, canAll, refreshKey, nonce])

  const mergeJob = (job: KbJob, insert: boolean) => setRows(prev => {
    const index = prev.findIndex(row => row.job_id === job.job_id)
    if (index >= 0) return prev.map((row, i) => i === index ? job : row)
    return insert ? [job, ...prev] : prev
  })

  // 外部更新（新发起、轮询结束）：同一条就地替换；没有则只在默认筛选下插到最前
  useEffect(() => {
    if (updatedJob) mergeJob(updatedJob, isDefault(appliedRef.current))
  }, [updatedJob])

  const loadMore = () => {
    if (!cursor) return
    listRef.current?.abort()
    const abort = new AbortController()
    listRef.current = abort
    setMoreBusy(true); setMoreError('')
    api.listJobs(toQuery(applied, canAll, cursor), abort.signal).then(page => {
      if (abort.signal.aborted) return
      setRows(prev => [...prev, ...page.items.filter(item => !prev.some(row => row.job_id === item.job_id))])
      setCursor(page.next_cursor); setMoreBusy(false)
    }, reason => {
      if (abort.signal.aborted) return
      setMoreBusy(false); setMoreError(kbErrorMessage(reason))
    })
  }

  const search = () => {
    if (draft.from && draft.to && draft.from > draft.to) { setDateError('开始日期不能晚于结束日期'); return }
    setDateError('')
    setApplied({ ...draft })
  }
  const resetFilters = () => { setDateError(''); setDraft(defaultFilters()); setApplied(defaultFilters()) }
  const set = (key: keyof Filters) => (event: { target: { value: string } }) => setDraft(prev => ({ ...prev, [key]: event.target.value }))

  const columns: TableColumn<KbJob>[] = [
    { key: 'created_at', title: '时间', width: 150, render: job => kbLocalTime(job.created_at) },
    { key: 'species_name', title: '品种', minWidth: 90, truncate: true },
    { key: 'unit_name', title: '塘或地块', minWidth: 110, render: job => job.unit_name ?? '—', truncate: true },
    { key: 'created_by', title: '发起人', minWidth: 90, render: job => job.created_by.is_me ? '我' : job.created_by.name, truncate: true },
    { key: 'origin', title: '来源', width: 100, render: job => ORIGIN_TEXT[job.origin] ?? job.origin },
    { key: 'state', title: '状态', minWidth: 110, render: job => <Pill tone={STATE_TONE[job.state] ?? 'neutral'}>{job.state_label}</Pill> },
    { key: 'result', title: 'AI 结果', minWidth: 180, render: aiSummary, truncate: true },
    { key: 'review', title: '判断', width: 90, render: job => job.review ? (job.review.verdict === 'CORRECT' ? '说对了' : '说错了') : '未判断' },
  ]
  // 服务端只给平台超管发 model 字段
  if (rows.some(row => 'model' in row)) columns.push({ key: 'model', title: '模型', minWidth: 120, render: job => job.model ?? '—', truncate: true })

  return <section aria-label="识别记录" className="kb-records">
    <h3>识别记录</h3>
    <Toolbar label="筛选条件" end={<>
      <Button variant="primary" onClick={search}>查询</Button>
      <Button onClick={resetFilters}>重置筛选</Button>
    </>}>
      {canAll && <Select label="范围" value={draft.scope} options={[{ value: 'mine', label: '我的记录' }, { value: 'all', label: '全公司' }]} onChange={set('scope')} />}
      <Select label="品种" value={draft.species_key} options={[{ value: '', label: '全部' }, ...config.species.map(s => ({ value: s.key, label: s.name }))]} onChange={set('species_key')} />
      <Select label="状态" value={draft.state} options={[{ value: '', label: '全部' }, ...STATE_OPTIONS]} onChange={set('state')} />
      <Select label="判断" value={draft.reviewed} options={[{ value: '', label: '全部' }, { value: 'yes', label: '已判断' }, { value: 'no', label: '待判断' }]} onChange={set('reviewed')} />
      {units.length > 0 && <Select label="塘或地块" value={draft.unit_id} options={[{ value: '', label: '全部' }, ...units.map(u => ({ value: u.unit_id, label: u.name }))]} onChange={set('unit_id')} />}
      <TextField label="开始日期" type="date" value={draft.from} onChange={set('from')} />
      <TextField label="结束日期" type="date" value={draft.to} onChange={set('to')} />
    </Toolbar>
    {dateError && <p role="alert">{dateError}</p>}
    <Table
      caption="识别记录"
      columns={columns}
      rows={rows}
      rowKey="job_id"
      state={status === 'ready' ? (rows.length ? 'ready' : 'empty') : status}
      emptyText={isDefault(applied) ? '还没有识别记录' : '没有符合条件的记录'}
      errorText={error}
      onRetry={() => setNonce(n => n + 1)}
      onRowClick={job => setOpenId(job.job_id)}
    />
    {status === 'ready' && cursor && <Button loading={moreBusy} onClick={loadMore}>加载更多</Button>}
    {moreError && <p role="alert">{moreError}</p>}
    <KbJobDrawer
      api={api} client={client} company={company} jobId={openId} config={config} retryAllowed={retryAllowed}
      onClose={() => setOpenId(null)}
      onChanged={job => mergeJob(job, false)}
      onRetried={onRetried}
      onOpenEntry={onOpenEntry}
    />
  </section>
}
