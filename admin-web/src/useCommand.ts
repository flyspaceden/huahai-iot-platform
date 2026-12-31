// 写操作的提交：结果不明时用原编号、原内容重试。
import { useCallback, useEffect, useRef, useState } from 'react'
import { uiError } from './uiError'

export const reasonOf = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const statusOf = (error: unknown) => error && typeof error === 'object' && 'status' in error ? Number(error.status) || 0 : 0
/** 没有这个对象，或者这个人看不到（服务端一律按没有回答）；地址栏的编号写错了也算。 */
export const notFound = (error: unknown) => [404, 422].includes(statusOf(error))
const signedOut = (error: unknown) => statusOf(error) === 401 || /^AUTH_/.test(reasonOf(error))
/** 不知道服务端存上没有：断网、5xx、请求被中止、并发冲突、上一次还在处理。只有服务端明确拒绝的才不算。 */
export function uncertainResult(error: unknown): boolean {
  const code = reasonOf(error), status = statusOf(error)
  // 联网方式的这两个是明确拒绝，名字里碰巧也有 NETWORK
  if (/^NETWORK_(RETRY_UNAVAILABLE|SWITCH_UNSUPPORTED)$/.test(code)) return false
  if (/NETWORK|HTTP_5|RESPONSE_INVALID|^(SERIALIZATION_CONFLICT|DATABASE_OPERATION_REJECTED|IDEMPOTENCY_REQUEST_IN_PROGRESS)$/.test(code) || status >= 500) return true
  return !(status >= 400 || signedOut(error) || /FORBIDDEN|NOT_FOUND|INACTIVE|CONFLICT|EXISTS|VALIDATION|INVALID|REQUIRED|REUSED|PRESENT|HTTP_4/.test(code))
}

const MESSAGES: Record<string, string> = {
  STATION_ACTIVE_GATEWAYS_PRESENT: '这个基地名下还有盒子，暂时不能停用。',
  STATION_GATEWAYS_INSTALLED_ELSEWHERE: '有盒子是在这个基地接入的，现在装在别的基地，停用会让它停止上报，请联系平台。',
  STATION_ACTIVE_SENSORS_PRESENT: '这个基地还有旧版探头登记，请联系平台处理。',
  STATION_ACTIVE_ORGANIZATION_REQUIRED: '公司还没启用，请先启用公司。',
}
/** 数据库拒绝：第一次也可能是连接断在存上之后；同一个编号再发还是拒绝，就是没存上。 */
const DATABASE_REJECTED = 'DATABASE_OPERATION_REJECTED'
const NOT_SAVED = '没有保存成功，请稍后再试。'
const explain = (error: unknown) => MESSAGES[reasonOf(error)] ?? uiError(error, '没有保存成功，请核对后重试。').replace(/\s*·\s*trace_id=\S+$/, '')
const CHANGED_BY_OTHERS = '别人刚改过，请核对后再保存。'
/** 停用、恢复、启用没有要保存的内容，碰到版本冲突用这句。 */
export const TRY_AGAIN = '别人刚改过，请再试一次。'
export const NOT_REREAD = '别人刚改过，最新内容没有读出来，请再点一次。'

type Send<T> = (key: string) => Promise<T>
/** 版本冲突时重读：已经是想要的样子就返回结果（当作成功），不是就换成新版本、返回 undefined。 */
type OnConflict<T> = () => Promise<T | undefined>
/** rejected：上一次发出去，数据库拒绝了。 */
type Attempt = { key: string; send: Send<unknown>; onConflict?: OnConflict<unknown>; rejected?: boolean }
/**
 * 一次提交：结果不明时留住同一个编号和同一份内容，下次 run 原样重发；明确失败才换新编号。
 * 一张表单要发几个请求时，用 run(send, onConflict) 一个一个发；结果不明时 run 只重发上次那个。
 */
export function useCommand<T>(send?: Send<T>, onConflict?: OnConflict<T>, conflictText = CHANGED_BY_OTHERS) {
  const [busy, setBusy] = useState(false), [uncertain, setUncertain] = useState(false), [error, setError] = useState('')
  const latest = useRef({ send, onConflict, conflictText }), held = useRef<Attempt | null>(null)
  const locked = useRef(false), alive = useRef(true)
  latest.current = { send, onConflict, conflictText }
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])
  // 编号只在内存里：提交中或结果不明时刷新会丢掉它，再建一次就重复了，所以先提醒
  const unsettled = busy || uncertain
  useEffect(() => {
    if (!unsettled) return
    const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsettled])
  /** 成功返回结果；失败、页面已离开（换公司、关掉）返回 undefined。 */
  const run = useCallback(async <R = T>(once?: Send<R>, conflict?: OnConflict<R>): Promise<R | undefined> => {
    if (locked.current) return undefined
    const next = once ? { send: once, onConflict: conflict } : latest.current
    const attempt: Attempt = held.current ?? { key: crypto.randomUUID(), send: next.send!, onConflict: next.onConflict }
    locked.current = true
    setBusy(true); setError('')
    try {
      const result = await attempt.send(attempt.key)
      held.current = null
      if (!alive.current) return undefined
      setUncertain(false)
      return result as R
    } catch (reason) {
      if (reasonOf(reason) === 'VERSION_CONFLICT' && attempt.onConflict) {
        held.current = null
        let settled: unknown, message = latest.current.conflictText
        try { settled = await attempt.onConflict() } catch { message = NOT_REREAD }
        if (!alive.current) return undefined
        setUncertain(false)
        if (settled === undefined) setError(message)
        return settled as R | undefined
      }
      const rejected = reasonOf(reason) === DATABASE_REJECTED, refused = rejected && attempt.rejected === true
      attempt.rejected = rejected
      // 上次结果不明、这次只是没登录或太频繁：仍不知道上次存上没有，编号继续留着
      const unknown = !refused && uncertainResult(reason) || held.current !== null && (signedOut(reason) || statusOf(reason) === 429)
      held.current = unknown ? attempt : null
      if (alive.current) {
        setUncertain(unknown)
        setError(unknown ? '还不确定有没有保存成功，请再点一次。' : refused ? NOT_SAVED : explain(reason))
      }
      return undefined
    } finally {
      locked.current = false
      if (alive.current) setBusy(false)
    }
  }, [])
  return { run, busy, uncertain, error }
}
