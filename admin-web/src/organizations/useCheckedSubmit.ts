// 带操作编号的提交：一次填写用同一个编号；结果不确定（网络中断、服务端 5xx）时自动用同一编号核对几次，
// 仍不确定就停在“再次核对”，绝不换编号重发，所以不会重复开通 / 重复添加。
import { useCallback, useEffect, useRef, useState } from 'react'
import { SESSION_ENDED_EVENT, sessionEnded } from '../governanceShared'
import { newOperationKey, openingErrorText, outcomeUncertain } from './companyOpening.api'

export type SubmitPhase = 'idle' | 'submitting' | 'checking' | 'unsure'

const DEFAULT_CHECK_DELAYS = [1000, 3000]
const sleep = (ms: number) => new Promise<void>(resolve => { window.setTimeout(resolve, ms) })

export function useCheckedSubmit(unsureMessage: string, checkDelaysMs: number[] = DEFAULT_CHECK_DELAYS) {
  const [phase, setPhase] = useState<SubmitPhase>('idle')
  const [error, setError] = useState('')
  const key = useRef(newOperationKey())
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  const run = useCallback(async <T,>(task: (key: string) => Promise<T>): Promise<T | undefined> => {
    setError(''); setPhase('submitting')
    for (let attempt = 0; ; attempt += 1) {
      try {
        const result = await task(key.current)
        if (alive.current) setPhase('idle')
        return alive.current ? result : undefined
      } catch (reason) {
        if (!alive.current) return undefined
        // 登录已失效：交给外壳回到登录页，不在表单里报错
        if (sessionEnded(reason)) { setPhase('idle'); window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return undefined }
        if (!outcomeUncertain(reason)) { setPhase('idle'); setError(openingErrorText(reason)); return undefined }
        if (attempt >= checkDelaysMs.length) { setPhase('unsure'); setError(unsureMessage); return undefined }
        setPhase('checking')
        await sleep(checkDelaysMs[attempt])
        if (!alive.current) return undefined
      }
    }
  }, [checkDelaysMs, unsureMessage])

  /** 换下一次填写：新编号、清空状态。 */
  const reset = useCallback(() => { key.current = newOperationKey(); setPhase('idle'); setError('') }, [])

  return { phase, error, run, reset, busy: phase === 'submitting' || phase === 'checking', locked: phase !== 'idle' }
}
