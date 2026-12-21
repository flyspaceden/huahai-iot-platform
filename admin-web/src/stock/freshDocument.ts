// 提交前重读：别人刚用这份单据开了单，或填的合同编号已经开过单，就先提醒，再点一次才提交。
import { useRef, useState } from 'react'
import { uiError } from '../uiError'
import { stockApi, type DocDetail, type Purpose } from './stock.api'

const numbers = (slips: Array<{ no: string }>) => slips.map(slip => slip.no).join('、')
export function useFreshDocument(initial: DocDetail | null, purpose: Purpose) {
  const [doc, setDoc] = useState(initial), [checking, setChecking] = useState(false), running = useRef(false)
  // 打开时就写在页面上的不用再提醒
  const seen = useRef(new Set([...initial?.used_by ?? [], ...initial?.duplicates ?? []].map(slip => slip.id)))
  /** 返回要显示的提醒；空就是可以提交，null 是上一次还没读完。 */
  async function check(contractNo: string): Promise<string | null> {
    const contract = contractNo.trim()
    if (!initial && !contract) return ''
    if (running.current) return null
    running.current = true
    setChecking(true)
    try {
      const [latest, same] = await Promise.all([
        initial ? stockApi.document(initial.document_id) : null,
        !contract ? [] : purpose === 'RECEIPT' ? stockApi.receipts('', contract).then(page => page.items.map(row => ({ id: row.receipt_id, no: row.receipt_no, status: row.status })))
          : stockApi.shipments('', contract).then(page => page.items.map(row => ({ id: row.shipment_id, no: row.shipment_no, status: row.status }))),
      ])
      const fresh = (slip: { id: string; status: string }) => slip.status === 'ACTIVE' && !seen.current.has(slip.id)
      const used = latest?.used_by.filter(fresh) ?? [], repeated = same.filter(slip => fresh(slip) && !used.some(item => item.id === slip.id))
      for (const slip of [...used, ...repeated]) seen.current.add(slip.id)
      if (latest) setDoc(latest)
      const found = [used.length ? `这份单据刚开了 ${numbers(used)}` : '', repeated.length ? `合同编号 ${contract} 已经开过 ${numbers(repeated)}` : ''].filter(Boolean)
      return found.length ? `${found.join('，')}，还要再开就再点一次` : ''
    } catch (reason) { return uiError(reason) } finally { running.current = false; setChecking(false) }
  }
  return { doc, checking, check }
}
