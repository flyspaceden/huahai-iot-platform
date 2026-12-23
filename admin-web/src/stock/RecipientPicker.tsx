// 出库的收货方：平台上的公司、已有的零售客户，或当场新建零售客户。
import { useEffect, useMemo, useRef, useState } from 'react'
import { Button, TextField } from '../design'
import { Check } from './LineEditor'
import { plain, type Candidate, type Issue } from './match'
import type { Company, Customer, Recipient } from './stock.api'

/** choice：'' 还没选、'NEW' 新零售客户、'COMPANY:编号'、'CUSTOMER:编号'。 */
export type RecipientDraft = { choice: string; name: string; phone: string }
export const choiceOf = (item: Pick<Candidate, 'type' | 'id'>) => `${item.type}:${item.id}`
export function readRecipient(draft: RecipientDraft): Recipient | null {
  const [type, ...rest] = draft.choice.split(':'), id = rest.join(':')
  if (type === 'COMPANY') return { organization_id: id }
  if (type === 'CUSTOMER') return { customer_id: id }
  return type === 'NEW' && draft.name.trim() ? { customer: { name: draft.name.trim(), phone: draft.phone.trim() || null } } : null
}

/** 不超过这么多家时一眼看得完，不放搜索。 */
const FEW = 5
export function RecipientPicker({ draft, similar, companies, customers, issues, onChange }: { draft: RecipientDraft; similar: Candidate[]; companies: Company[]; customers: Customer[]; issues: Issue[]; onChange: (draft: RecipientDraft) => void }) {
  const [changing, setChanging] = useState(false), [query, setQuery] = useState(''), find = useRef<HTMLInputElement>(null), swap = useRef<HTMLButtonElement>(null), moved = useRef(false)
  const all = useMemo(() => {
    const near = new Set(similar.map(choiceOf)), rows = [
      ...companies.map(item => ({ value: `COMPANY:${item.organization_id}`, name: item.name, detail: '' })),
      ...customers.map(item => ({ value: `CUSTOMER:${item.customer_id}`, name: item.name, detail: `零售${item.phone ? ` ${item.phone}` : ''}` })),
    ].sort((a, b) => a.name.localeCompare(b.name, 'zh', { numeric: true }))
    // 名称相近的排在最前
    return [...rows.filter(item => near.has(item.value)), ...rows.filter(item => !near.has(item.value))]
  }, [similar, companies, customers])
  const chosen = draft.choice === 'NEW' ? { name: '新的零售客户', detail: '' } : all.find(item => item.value === draft.choice), open = changing || !chosen
  const words = query.split(/\s+/).map(plain).filter(Boolean), found = all.filter(item => words.every(word => plain(item.name + item.detail).includes(word)))
  // 选好或要换时按钮和搜索框互相替换，光标跟过去
  useEffect(() => { if (moved.current) (open ? find.current : swap.current)?.focus(); moved.current = false }, [open])
  const pick = (choice: string) => {
    moved.current = open; setChanging(false); setQuery('')
    // 搜不到才新建的，搜的词就是名称
    onChange({ ...draft, choice, ...(choice === 'NEW' && query.trim() ? { name: query.trim() } : {}) })
  }
  return <>
    <div className="stock-party" data-open={open || undefined}><Check path="party" issues={issues}>{hint => <div className="ds-field" role="group" aria-label="收货方">
      <span className="ds-label">收货方</span>
      {!open ? <div className="stock-party__chosen"><strong>{chosen.name}</strong>{chosen.detail && <small>{chosen.detail}</small>}<Button ref={swap} size="sm" aria-label="换收货方" onClick={() => { moved.current = true; setChanging(true) }}>换</Button></div> : <>
        {all.length > FEW && <input ref={find} type="search" className="ds-control" aria-label="搜索收货方" placeholder="公司、客户名称、电话" value={query} onChange={event => setQuery(event.target.value)} />}
        <ul className="stock-party__list">
          <li><button type="button" aria-pressed={draft.choice === 'NEW'} onClick={() => pick('NEW')}>新的零售客户{query.trim() && `“${query.trim()}”`}</button></li>
          {found.map(item => <li key={item.value}><button type="button" aria-pressed={item.value === draft.choice} onClick={() => pick(item.value)}>{item.name}{item.detail && <small>{item.detail}</small>}</button></li>)}
        </ul>
      </>}
      {hint && <p className="ds-hint">{hint}</p>}
    </div>}</Check></div>
    {draft.choice === 'NEW' && <>
      <Check path="name" issues={issues}>{hint => <TextField label="客户名称" maxLength={128} hint={hint} value={draft.name} onChange={event => onChange({ ...draft, name: event.target.value })} />}</Check>
      <Check path="phone" issues={issues}>{hint => <TextField label="电话" inputMode="tel" maxLength={32} hint={hint} value={draft.phone} onChange={event => onChange({ ...draft, phone: event.target.value })} />}</Check>
    </>}
  </>
}
