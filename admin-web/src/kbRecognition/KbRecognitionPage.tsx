// 农事后台「AI 识别」页面容器：读识别设置，按服务端 config.caps 决定发起区与重新识别；
// 上半区左发起、右结果，下半区识别记录。换公司/换账号时由父组件 key 整体重挂，旧请求不会写进新页面。
import { useCallback, useEffect, useMemo, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { EmptyState, ErrorState, Loading } from '../design'
import '../kb-recognition.css'
import { KbEntryPreview } from './KbEntryPreview'
import { KbLivePanel } from './KbLivePanel'
import { KbRecords } from './KbRecords'
import { KbStartPanel } from './KbStartPanel'
import { kbErrorMessage, kbRecognitionApi, type KbCandidate, type KbConfig, type KbJob } from './kbRecognition.api'

type ConfigState = { status: 'loading' } | { status: 'forbidden' } | { status: 'error'; message: string } | { status: 'ready'; config: KbConfig }

export default function KbRecognitionPage({ client, company, userId, platformAdmin, units, onPendingChange }: {
  client: FarmClient
  company: string
  userId: string
  platformAdmin: boolean
  units: Array<{ unit_id: string; name: string }>
  onPendingChange?: (pending: boolean) => void
}) {
  const api = useMemo(() => kbRecognitionApi(client, company), [client, company])
  const [state, setState] = useState<ConfigState>({ status: 'loading' })
  const [attempt, setAttempt] = useState(0)
  // 当前任务（右侧结果面板显示、轮询）与最近一次变化的任务（记录表就地刷新或插入）
  const [currentJob, setCurrentJob] = useState<KbJob | null>(null)
  const [updatedJob, setUpdatedJob] = useState<KbJob | null>(null)
  const [entry, setEntry] = useState<{ species_key: string; entry_id: string; name: string } | null>(null)

  useEffect(() => {
    const abort = new AbortController()
    setState({ status: 'loading' })
    api.config(abort.signal).then(config => {
      if (!abort.signal.aborted) setState({ status: 'ready', config })
    }, reason => {
      if (abort.signal.aborted) return
      const status = reason && typeof reason === 'object' ? (reason as { status?: unknown }).status : undefined
      setState(status === 403 ? { status: 'forbidden' } : { status: 'error', message: kbErrorMessage(reason) })
    })
    return () => abort.abort()
  }, [api, attempt])

  const onJob = useCallback((job: KbJob) => { setCurrentJob(job); setUpdatedJob(job) }, [])
  const openEntry = useCallback((c: KbCandidate) => setEntry({ species_key: c.species_key, entry_id: c.entry_id, name: c.name }), [])

  if (state.status === 'loading') return <section className="kb-page"><Loading label="正在读取识别设置…" /></section>
  if (state.status === 'forbidden') return <section className="kb-page"><EmptyState title="当前账号没有 AI 识别权限" /></section>
  if (state.status === 'error') return <section className="kb-page"><ErrorState message={state.message} onRetry={() => setAttempt(n => n + 1)} /></section>

  const { config } = state
  const canCreate = config.caps.create
  const retryAllowed = config.caps.create && config.enabled

  let start
  if (!config.enabled) start = <EmptyState title="AI 识别暂未开放" description="开放后可在这里上传照片识别病虫害；以前的识别记录仍可查看。" />
  else if (!canCreate) start = <p role="note" className="kb-result-hint">{platformAdmin ? '平台账号只能查看和判断识别记录，不能发起或重新识别。' : '当前账号只能查看和判断识别记录。'}</p>
  else start = <KbStartPanel api={api} client={client} company={company} userId={userId} config={config} units={units} onCreated={onJob} onPendingChange={onPendingChange} />

  return <section className="kb-page">
    <div className="kb-top">
      <div className="kb-top-start">{start}</div>
      {/* 未开放时不显示结果面板（以免出现“点开始识别”的提示），记录照常可看 */}
      {canCreate && config.enabled && <KbLivePanel api={api} client={client} company={company} job={currentJob} disclaimer={config.disclaimer} retryAllowed={retryAllowed} onJobChanged={onJob} onOpenEntry={openEntry} />}
    </div>
    <KbRecords api={api} client={client} company={company} config={config} units={units} retryAllowed={retryAllowed} refreshKey={0} updatedJob={updatedJob} onRetried={onJob} onOpenEntry={openEntry} />
    <KbEntryPreview target={entry} onClose={() => setEntry(null)} />
  </section>
}
