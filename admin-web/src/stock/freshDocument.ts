// 提交前重读单据：核对这段时间里别人刚用它开了单，就先提醒，再点一次才提交。
import { useRef, useState } from 'react'
import { uiError } from '../uiError'
import { stockApi, type DocDetail } from './stock.api'

export function useFreshDocument(initial: DocDetail | null) {
  const [doc, setDoc] = useState(initial), [checking, setChecking] = useState(false), running = useRef(false)
  const seen = useRef(new Set(initial?.used_by.map(slip => slip.id)))
  /** 返回要显示的提醒；空就是可以提交，null 是上一次还没读完。 */
  async function check(): Promise<string | null> {
    if (!initial) return ''
    if (running.current) return null
    running.current = true
    setChecking(true)
    try {
      const latest = await stockApi.document(initial.document_id), added = latest.used_by.filter(slip => slip.status === 'ACTIVE' && !seen.current.has(slip.id))
      for (const slip of latest.used_by) seen.current.add(slip.id)
      setDoc(latest)
      return added.length ? `这份单据刚开了 ${added.map(slip => slip.no).join('、')}，还要再开就再点一次` : ''
    } catch (reason) { return uiError(reason) } finally { running.current = false; setChecking(false) }
  }
  return { doc, checking, check }
}
