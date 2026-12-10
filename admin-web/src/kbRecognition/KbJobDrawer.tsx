// 识别详情抽屉：先读详情（列表行没有 reason），显示照片、基本信息、结果、判断行、判断表单与重新识别。
// 切换记录时中止旧请求并丢弃迟到回包。
import { useCallback, useEffect, useRef, useState } from 'react'
import type { FarmClient } from '../api/farm'
import { Button, Drawer, ErrorState, Loading } from '../design'
import { KbPhotos } from './KbPhotos'
import { KbResultView } from './KbResultView'
import { KbReviewForm, type KbReviewInput } from './KbReviewForm'
import { refreshAiQuota } from '../aiMembership/aiQuota'
import {
  isKbTerminal, kbErrorMessage, reuseCommandId,
  type KbAnswer, type KbApi, type KbCandidate, type KbConfig, type KbJob, type KbReview, type KbReviewBody,
} from './kbRecognition.api'

const ORIGIN_TEXT = { MINIAPP: '小程序', ADMIN_WEB: '电脑后台' } as const
type Slot = { current: { key: string; id: string } | null }

/** 本地时间 YYYY-MM-DD HH:mm */
export function kbLocalTime(iso: string): string {
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  const p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

/** 正确答案文字（与小程序一致）：条目名 / 库里没有 / 库里没有（名称）/ 照片看不清 */
export function kbAnswerText(answer: KbAnswer): string {
  if (answer.type === 'ENTRY') return answer.name ?? answer.entry_id
  if (answer.type === 'NOT_IN_LIBRARY') return answer.name ? `库里没有（${answer.name}）` : '库里没有'
  return '照片看不清'
}

export function kbReviewLine(review: KbReview | null): string {
  if (!review) return '尚未判断'
  const who = `${review.reviewer_name}（${review.reviewer_origin === 'PLATFORM' ? '平台' : '公司'}）`
  const answer = review.answer ? `，正确答案：${kbAnswerText(review.answer)}` : ''
  return `${who}${kbLocalTime(review.reviewed_at)} 判断：${review.verdict === 'CORRECT' ? '说对了' : '说错了'}${answer}`
}

const isConflict = (reason: unknown) => Boolean(reason && typeof reason === 'object' && (reason as { reasonCode?: unknown }).reasonCode === 'COMMAND_PAYLOAD_CONFLICT')

type Loaded = { jobId: string; job: KbJob } | { jobId: string; error: string }

export function KbJobDrawer({ api, client, company, jobId, config, retryAllowed, onClose, onChanged, onRetried, onOpenEntry }: {
  api: KbApi; client: FarmClient; company: string; jobId: string | null; config: KbConfig; retryAllowed: boolean
  onClose: () => void; onChanged: (job: KbJob) => void; onRetried: (job: KbJob) => void; onOpenEntry: (c: KbCandidate) => void
}) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [busy, setBusy] = useState<'refresh' | 'review' | 'retry' | null>(null)
  const [notice, setNotice] = useState('')
  const [opError, setOpError] = useState('')
  const readRef = useRef<AbortController | null>(null)
  const opRef = useRef<AbortController | null>(null)
  const activeId = useRef<string | null>(jobId)
  const reviewSlot: Slot = useRef<Slot['current']>(null)
  const retrySlot: Slot = useRef<Slot['current']>(null)

  const read = useCallback((id: string, notify: boolean) => {
    readRef.current?.abort()
    const abort = new AbortController()
    readRef.current = abort
    if (notify) setBusy('refresh')
    api.getJob(id, abort.signal).then(job => {
      if (abort.signal.aborted) return
      setLoaded({ jobId: id, job })
      setBusy(null)
      if (notify) onChanged(job)
    }, reason => {
      if (abort.signal.aborted) return
      setBusy(null)
      if (notify) setOpError(kbErrorMessage(reason))
      else setLoaded({ jobId: id, error: kbErrorMessage(reason) })
    })
  }, [api, onChanged])

  useEffect(() => {
    activeId.current = jobId
    opRef.current?.abort()
    reviewSlot.current = null
    retrySlot.current = null
    setLoaded(null); setBusy(null); setNotice(''); setOpError('')
    if (jobId) read(jobId, false)
    return () => { readRef.current?.abort(); opRef.current?.abort() }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 只在换记录时重读
  }, [jobId, api])

  const current = loaded && loaded.jobId === jobId ? loaded : null
  const job = current && 'job' in current ? current.job : null

  const startOp = () => {
    opRef.current?.abort()
    const abort = new AbortController()
    opRef.current = abort
    setNotice(''); setOpError('')
    return abort
  }

  const submitReview = (input: KbReviewInput) => {
    if (!job) return
    const abort = startOp()
    const id = reuseCommandId(reviewSlot, JSON.stringify(input))
    setBusy('review')
    api.reviewJob(job.job_id, { ...input, client_command_id: id } as KbReviewBody, abort.signal).then(updated => {
      if (abort.signal.aborted || activeId.current !== job.job_id) return
      reviewSlot.current = null
      setLoaded({ jobId: job.job_id, job: updated })
      setBusy(null)
      setNotice('已保存判断')
      onChanged(updated)
    }, reason => {
      if (abort.signal.aborted) return
      // 同一编号内容不一致：下次提交换新编号
      if (isConflict(reason)) reviewSlot.current = null
      setBusy(null)
      setOpError(kbErrorMessage(reason))
    })
  }

  const retry = () => {
    if (!job) return
    const abort = startOp()
    const id = reuseCommandId(retrySlot, job.job_id)
    setBusy('retry')
    api.retryJob(job.job_id, id, abort.signal).then(created => {
      if (abort.signal.aborted || activeId.current !== job.job_id) return
      retrySlot.current = null
      refreshAiQuota() // 顶栏 AI 额度细线重新取
      setBusy(null)
      onRetried(created)
      onClose()
    }, reason => {
      if (abort.signal.aborted) return
      if (isConflict(reason)) retrySlot.current = null
      setBusy(null)
      setOpError(kbErrorMessage(reason))
    })
  }

  let body
  if (!current) body = <Loading />
  else if (!job) body = <ErrorState message={'error' in current ? current.error : ''} onRetry={() => { if (jobId) { setLoaded(null); read(jobId, false) } }} />
  else body = <div className="kb-job-detail">
    <section aria-label="识别照片">
      <h4>识别照片</h4>
      <KbPhotos client={client} company={company} images={job.images} title="识别照片" />
    </section>
    <dl className="kb-job-meta">
      <dt>品种</dt><dd>{job.species_name}</dd>
      <dt>塘或地块</dt><dd>{job.unit_name ?? '—'}</dd>
      {job.note && <><dt>备注</dt><dd>{job.note}</dd></>}
      <dt>发起人</dt><dd>{job.created_by.is_me ? '我' : job.created_by.name}（{ORIGIN_TEXT[job.origin] ?? job.origin}）</dd>
      <dt>时间</dt><dd>{kbLocalTime(job.created_at)}</dd>
    </dl>
    {job.retry_of && <p>重新识别自较早的一条记录</p>}
    <KbResultView job={job} disclaimer={config.disclaimer} onOpenEntry={onOpenEntry} showModel />
    <p className="kb-review-line">{kbReviewLine(job.review)}</p>
    {job.caps.review && <KbReviewForm key={`${job.job_id}:${job.review?.reviewed_at ?? ''}`} job={job} species={config.species} onSubmit={submitReview} busy={busy === 'review'} />}
    {notice && <p role="status">{notice}</p>}
    {opError && <p role="alert">{opError}</p>}
  </div>

  // 重新识别只给已结束的记录：排队/识别中时 caps.retry 与状态无关，避免再发起一次付费调用
  const terminal = job ? isKbTerminal(job.state) : false
  const canRetry = Boolean(job && terminal && retryAllowed && job.caps.retry)
  const footer = job && (!terminal || canRetry) ? <>
    {!terminal && <Button loading={busy === 'refresh'} disabled={busy !== null && busy !== 'refresh'} onClick={() => { setNotice(''); setOpError(''); read(job.job_id, true) }}>刷新</Button>}
    {canRetry && <Button variant="primary" loading={busy === 'retry'} disabled={busy !== null && busy !== 'retry'} onClick={retry}>重新识别</Button>}
  </> : undefined

  return <Drawer open={Boolean(jobId)} onClose={onClose} title="识别详情" size="lg" footer={footer}>
    {body}
  </Drawer>
}
