// AI 识别结果轮询（约定 §5）：前 60 秒每 1 秒、之后每 3 秒，满 180 秒停止。
// 用 setTimeout 链：上一次请求回来之前不发下一次；终态、超时、卸载、换任务时停止并中止请求。
import { useCallback, useEffect, useRef, useState } from 'react'
import { isKbTerminal, kbErrorMessage, kbPollDelay, type KbApi, type KbJob } from './kbRecognition.api'
import { refreshAiQuota } from '../aiMembership/aiQuota'

interface Polled { jobId: string; job: KbJob; timedOut: boolean; error: string }

/** 这几类说明没权限或记录不在了，再轮询也没用，直接停 */
function isFatal(reason: unknown) {
  const status = reason && typeof reason === 'object' ? (reason as { status?: unknown }).status : undefined
  return status === 401 || status === 403 || status === 404
}

/** onJob（可选）：每次从服务端拿到任务内容都回调一次（含手动刷新），供父组件刷新记录表 */
export function useKbJobPolling(api: KbApi, job: KbJob | null, onJob?: (job: KbJob) => void): { job: KbJob | null; timedOut: boolean; error: string; refresh: () => void } {
  const [polled, setPolled] = useState<Polled | null>(null)
  // 父组件每次渲染可能给新的 api 对象；只按 job_id 重启轮询，请求时取最新的 api
  const apiRef = useRef(api); apiRef.current = api
  const onJobRef = useRef(onJob); onJobRef.current = onJob
  const jobId = job?.job_id ?? ''
  const startState = job?.state
  const inflight = useRef<AbortController | null>(null)

  useEffect(() => {
    // 换任务（含置空）时中止上一个任务还没回来的手动刷新
    const cancelRefresh = () => { inflight.current?.abort(); inflight.current = null }
    if (!jobId || !startState || isKbTerminal(startState)) return cancelRefresh
    const abort = new AbortController()
    const startedAt = Date.now()
    let timer: ReturnType<typeof setTimeout> | undefined
    const schedule = () => {
      const delay = kbPollDelay(Date.now() - startedAt)
      if (delay === null) { setPolled(prev => prev && prev.jobId === jobId ? { ...prev, timedOut: true } : { jobId, job: job!, timedOut: true, error: '' }); return }
      timer = setTimeout(() => { void tick() }, delay)
    }
    const tick = async () => {
      const controller = new AbortController()
      const stop = () => controller.abort()
      abort.signal.addEventListener('abort', stop)
      inflight.current = controller
      try {
        const next = await apiRef.current.getJob(jobId, controller.signal)
        if (abort.signal.aborted) return
        setPolled({ jobId, job: next, timedOut: false, error: '' })
        onJobRef.current?.(next)
        // 识别结束（AI 已用过或被拒）：顶栏 AI 额度细线重新取
        if (isKbTerminal(next.state)) { refreshAiQuota(); return }
        schedule()
      } catch (reason) {
        if (abort.signal.aborted) return
        if (isFatal(reason)) { setPolled(prev => ({ jobId, job: prev && prev.jobId === jobId ? prev.job : job!, timedOut: false, error: kbErrorMessage(reason) })); return }
        // 网络类错误：继续轮询到截止时间
        schedule()
      } finally {
        abort.signal.removeEventListener('abort', stop)
        if (inflight.current === controller) inflight.current = null
      }
    }
    schedule()
    return () => { abort.abort(); if (timer !== undefined) clearTimeout(timer); cancelRefresh() }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 只在换任务时重启；job 本身的后续变化由轮询结果接管
  }, [jobId])

  const refresh = useCallback(() => {
    if (!jobId || inflight.current) return
    const controller = new AbortController()
    inflight.current = controller
    apiRef.current.getJob(jobId, controller.signal).then(next => {
      if (controller.signal.aborted) return
      setPolled(prev => ({ jobId, job: next, timedOut: prev && prev.jobId === jobId ? prev.timedOut : false, error: '' }))
      onJobRef.current?.(next)
    }, reason => {
      if (controller.signal.aborted) return
      setPolled(prev => prev && prev.jobId === jobId ? { ...prev, error: kbErrorMessage(reason) } : prev)
    }).finally(() => { if (inflight.current === controller) inflight.current = null })
  }, [jobId])

  // 换了任务、轮询结果还没到时，直接给传入的任务
  if (!job) return { job: null, timedOut: false, error: '', refresh }
  if (!polled || polled.jobId !== job.job_id) return { job, timedOut: false, error: '', refresh }
  return { job: polled.job, timedOut: polled.timedOut, error: polled.error, refresh }
}
