// 识别记录：最新在前，点行打开详情抽屉。范围选择只看 config.caps.review。
// 接口只给下一页的游标、不给总数，所以一页一页翻，也不写“共几条”。
import { useEffect, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { ListFrame, Pill, Table, useServerList, type ServerQuery, type TableColumn, type Tone } from '../design'
import { dayParams } from '../farmList'
import { KbJobDrawer, kbLocalTime } from './KbJobDrawer'
import { kbErrorMessage, type KbApi, type KbCandidate, type KbConfig, type KbJob, type KbJobFilters, type KbJobState } from './kbRecognition.api'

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

function toQuery({ filters, limit, cursor }: ServerQuery, canAll: boolean): KbJobFilters {
  const { date_from: from, date_to: to } = dayParams(filters.time ?? '')
  if (from && to && from > to) throw new Error('开始日期不能晚于结束日期')
  const query: KbJobFilters = { scope: canAll && filters.scope !== 'mine' ? 'all' : 'mine' }
  if (filters.species_key) query.species_key = filters.species_key
  if (filters.state) query.state = filters.state as KbJobState
  if (filters.reviewed) query.reviewed = filters.reviewed as 'yes' | 'no'
  // 只有识别完成的才能判断：找“待判断”时不混进失败的和还在识别的
  if (filters.reviewed === 'no' && !filters.state) query.state = 'SUCCEEDED'
  if (filters.unit_id) query.unit_id = filters.unit_id
  if (from) query.from = from
  if (to) query.to = to
  if (cursor) query.cursor = cursor
  query.limit = limit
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
  const [openId, setOpenId] = useState<string | null>(null)
  const list = useServerList({
    id: 'kb.records', scope: company, cursorOnly: true, refresh: refreshKey,
    load: async query => api.listJobs(toQuery(query, canAll), query.signal),
    filters: {
      reviewed: { all: '全部', label: '判断', kind: 'chips', options: [{ value: 'no', label: '待判断' }, { value: 'yes', label: '已判断' }] },
      ...(canAll ? { scope: { all: '全公司', label: '范围', options: [{ value: 'mine', label: '我的记录' }] } } : {}),
      species_key: { all: '全部品种', options: config.species.map(item => ({ value: item.key, label: item.name })) },
      state: { all: '全部状态', options: STATE_OPTIONS },
      unit_id: { all: '全部塘口和地块', label: '塘或地块', options: units.map(item => ({ value: item.unit_id, label: item.name })) },
      time: { all: '全部日期', label: '日期', kind: 'time' },
    },
    message: kbErrorMessage,
  })
  const { rows } = list

  const mergeJob = (job: KbJob, insert: boolean) => list.patch(prev => prev.some(row => row.job_id === job.job_id) ? prev.map(row => row.job_id === job.job_id ? job : row) : insert ? [job, ...prev] : prev)

  // 外部更新（新发起、轮询结束）：同一条就地替换；没有则只在没筛选的第一页插到最前
  useEffect(() => {
    if (updatedJob) mergeJob(updatedJob, !list.active && list.page === 1)
  }, [updatedJob])

  const columns: TableColumn<KbJob>[] = [
    { key: 'created_at', title: '时间', width: 150, render: job => kbLocalTime(job.created_at) },
    { key: 'species_name', title: '品种', minWidth: 90, truncate: true },
    { key: 'unit_name', title: '塘或地块', minWidth: 110, render: job => job.unit_name ?? '—', truncate: true },
    { key: 'created_by', title: '发起人', minWidth: 90, render: job => job.created_by.is_me ? '我' : job.created_by.name, truncate: true },
    { key: 'origin', title: '来源', width: 100, render: job => ORIGIN_TEXT[job.origin] ?? job.origin },
    { key: 'state', title: '状态', minWidth: 110, render: job => <Pill tone={STATE_TONE[job.state] ?? 'neutral'}>{job.state_label}</Pill> },
    { key: 'result', title: 'AI 结果', minWidth: 180, render: aiSummary, truncate: true },
    { key: 'review', title: '判断', width: 90, render: job => job.review ? (job.review.verdict === 'CORRECT' ? '说对了' : '说错了') : job.state === 'SUCCEEDED' ? '未判断' : '—' },
  ]
  // 服务端只给平台超管发 model 字段
  if (rows.some(row => 'model' in row)) columns.push({ key: 'model', title: '模型', minWidth: 120, render: job => job.model ?? '—', truncate: true })

  return <section aria-label="识别记录" className="kb-records">
    <h3>识别记录</h3>
    <ListFrame list={list} label="识别记录" empty="还没有识别记录">
      <Table caption="识别记录" columns={columns} rows={rows} rowKey="job_id" list={list} onRowClick={job => setOpenId(job.job_id)} />
    </ListFrame>
    <KbJobDrawer
      api={api} client={client} company={company} jobId={openId} config={config} retryAllowed={retryAllowed}
      onClose={() => setOpenId(null)}
      onChanged={job => mergeJob(job, false)}
      onRetried={onRetried}
      onOpenEntry={onOpenEntry}
    />
  </section>
}
