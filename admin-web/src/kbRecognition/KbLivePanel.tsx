// AI 识别结果面板：照片 + 状态/结果 + 刷新/重新识别。等待中的任务自动轮询（useKbJobPolling）。
import { useEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button } from '../design'
import { KbPhotos } from './KbPhotos'
import { KbResultView } from './KbResultView'
import { isKbTerminal, kbErrorMessage, reuseCommandId, type KbApi, type KbCandidate, type KbJob } from './kbRecognition.api'
import { useKbJobPolling } from './useKbJobPolling'
import { refreshAiQuota } from '../aiMembership/aiQuota'

export function KbLivePanel({ api, client, company, job, disclaimer, retryAllowed, onJobChanged, onOpenEntry }: {
  api: KbApi
  client: FarmClient
  company: string
  job: KbJob | null
  disclaimer: string
  retryAllowed: boolean
  onJobChanged: (job: KbJob) => void
  onOpenEntry: (c: KbCandidate) => void
}) {
  // 重新识别成功后本面板直接接着显示新任务；父组件换了别的任务（或置空）时以父组件为准
  const [retried, setRetried] = useState<{ from: string; job: KbJob } | null>(null)
  const current = job && retried && retried.from === job.job_id ? retried.job : job
  // 每次拿到新的任务内容都通知父组件（记录表刷新该行）
  const polling = useKbJobPolling(api, current, onJobChanged)
  const shown = polling.job

  const [retrying, setRetrying] = useState(false), [retryError, setRetryError] = useState('')
  const retryLock = useRef(false)
  const retrySlot = useRef<{ key: string; id: string } | null>(null)
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => abort.current?.abort(), [])
  // 换了任务：丢掉上一条的错误提示，中止还没回来的重新识别
  const shownId = shown?.job_id ?? ''
  useEffect(() => { setRetryError(''); return () => { abort.current?.abort(); abort.current = null; retryLock.current = false; setRetrying(false) } }, [shownId])

  async function retry() {
    if (!shown || retryLock.current) return
    retryLock.current = true; setRetrying(true); setRetryError('')
    const controller = new AbortController(); abort.current = controller
    const from = job?.job_id ?? shown.job_id
    try {
      // 同一条任务重试沿用同一个幂等编号，直到成功
      const clientJobId = reuseCommandId(retrySlot, shown.job_id)
      const next = await api.retryJob(shown.job_id, clientJobId, controller.signal)
      if (controller.signal.aborted) return
      retrySlot.current = null
      refreshAiQuota() // 顶栏 AI 额度细线重新取
      setRetried({ from, job: next })
      onJobChanged(next)
    } catch (reason) {
      if (controller.signal.aborted) return
      // 内容冲突：下次换新的幂等编号
      if ((reason as { reasonCode?: unknown } | null)?.reasonCode === 'COMMAND_PAYLOAD_CONFLICT') retrySlot.current = null
      setRetryError(kbErrorMessage(reason))
    } finally {
      if (abort.current === controller) { abort.current = null; retryLock.current = false; setRetrying(false) }
    }
  }

  if (!shown) return <section className="kb-live" aria-label="识别结果"><p className="kb-result-hint">上传照片并点“开始识别”后，结果会显示在这里。</p></section>

  const terminal = isKbTerminal(shown.state)
  return <section className="kb-live" aria-label="识别结果">
    <KbPhotos client={client} company={company} images={shown.images} title="识别照片" />
    <KbResultView job={shown} disclaimer={disclaimer} onOpenEntry={onOpenEntry} />
    {!terminal && polling.timedOut && <div className="kb-result">
      <p className="kb-result-hint">仍在识别，可稍后在识别记录里查看</p>
      <div><Button size="sm" onClick={polling.refresh}>刷新结果</Button></div>
    </div>}
    {polling.error && <p role="alert" className="form-error">{polling.error}</p>}
    {terminal && retryAllowed && shown.caps.retry && <div>
      <Button size="sm" variant="primary" disabled={retrying} onClick={() => { void retry() }}>{retrying ? '正在提交…' : '重新识别'}</Button>
    </div>}
    {retryError && <p role="alert" className="form-error">{retryError}</p>}
  </section>
}
