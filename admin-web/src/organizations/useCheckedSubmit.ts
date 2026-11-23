// 带操作编号的提交：一次填写用同一个编号；结果不确定（网络中断、服务端 5xx）时自动用同一编号核对几次，
// 仍不确定就停在“再次核对”，绝不换编号重发，所以不会重复开通 / 重复添加。
// 结果未定的那次填写（编号 + 内容）由页面保管：关掉抽屉再打开时用 resumeKey 接着核对，不会换新编号。
import { useCallback, useEffect, useRef, useState } from 'react'
import { SESSION_ENDED_EVENT, sessionEnded } from '../governanceShared'
import { newOperationKey, openingErrorText, outcomeUncertain } from './companyOpening.api'

export type SubmitPhase = 'idle' | 'submitting' | 'checking' | 'unsure'
/** ok：成功；failed：明确失败（服务端没有执行，可以改内容重交）；unsure：结果仍不确定（必须沿用同一编号）。 */
export type SubmitOutcome<T> = { status: 'ok'; value: T } | { status: 'failed' } | { status: 'unsure' }

const DEFAULT_CHECK_DELAYS = [1000, 3000]
const sleep = (ms: number) => new Promise<void>(resolve => { window.setTimeout(resolve, ms) })

export function useCheckedSubmit(unsureMessage: string, checkDelaysMs: number[] = DEFAULT_CHECK_DELAYS, resumeKey?: string) {
  // 接着上一次结果未定的填写：沿用它的编号，先停在“再次核对”
  const [phase, setPhase] = useState<SubmitPhase>(resumeKey ? 'unsure' : 'idle')
  const [error, setError] = useState(resumeKey ? unsureMessage : '')
  const key = useRef(resumeKey ?? newOperationKey())
  const alive = useRef(true)
  useEffect(() => { alive.current = true; return () => { alive.current = false } }, [])

  const run = useCallback(async <T,>(task: (key: string) => Promise<T>, checking = false): Promise<SubmitOutcome<T>> => {
    setError(''); setPhase(checking ? 'checking' : 'submitting')
    for (let attempt = 0; ; attempt += 1) {
      try {
        const value = await task(key.current)
        if (alive.current) setPhase('idle')
        return { status: 'ok', value }
      } catch (reason) {
        if (!alive.current) return { status: 'unsure' }
        // 登录已失效：交给外壳回到登录页，不在表单里报错（结果仍算不确定，页面保留这次填写）
        if (sessionEnded(reason)) { setPhase('unsure'); window.dispatchEvent(new Event(SESSION_ENDED_EVENT)); return { status: 'unsure' } }
        if (!outcomeUncertain(reason)) { setPhase('idle'); setError(openingErrorText(reason)); return { status: 'failed' } }
        if (attempt >= checkDelaysMs.length) { setPhase('unsure'); setError(unsureMessage); return { status: 'unsure' } }
        setPhase('checking')
        await sleep(checkDelaysMs[attempt])
        if (!alive.current) return { status: 'unsure' }
      }
    }
  }, [checkDelaysMs, unsureMessage])

  /** 换下一次填写：新编号、清空状态。 */
  const reset = useCallback(() => { key.current = newOperationKey(); setPhase('idle'); setError('') }, [])

  return { phase, error, run, reset, key: () => key.current, busy: phase === 'submitting' || phase === 'checking', locked: phase !== 'idle' }
}
