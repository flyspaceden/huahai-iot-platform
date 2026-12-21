// 出库的收货方：平台上的公司、已有的零售客户，或当场新建零售客户。
import { Select, TextField } from '../design'
import { Check } from './LineEditor'
import type { Candidate, Issue } from './match'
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

export function RecipientPicker({ draft, similar, companies, customers, issues, onChange }: { draft: RecipientDraft; similar: Candidate[]; companies: Company[]; customers: Customer[]; issues: Issue[]; onChange: (draft: RecipientDraft) => void }) {
  const near = new Set(similar.map(choiceOf)), rest = [
    ...companies.map(item => ({ value: `COMPANY:${item.organization_id}`, label: item.name })),
    ...customers.map(item => ({ value: `CUSTOMER:${item.customer_id}`, label: `${item.name}（零售${item.phone ? ` ${item.phone}` : ''}）` })),
  ]
  // 名称相近的排在最前
  const options = [...rest.filter(item => near.has(item.value)), { value: 'NEW', label: '新的零售客户' }, ...rest.filter(item => !near.has(item.value))]
  return <>
    <Check path="party" issues={issues}>{hint => <Select label="收货方" placeholder="请选择" hint={hint} options={options} value={draft.choice} onChange={event => onChange({ ...draft, choice: event.target.value })} />}</Check>
    {draft.choice === 'NEW' && <>
      <Check path="name" issues={issues}>{hint => <TextField label="客户名称" maxLength={128} hint={hint} value={draft.name} onChange={event => onChange({ ...draft, name: event.target.value })} />}</Check>
      <Check path="phone" issues={issues}>{hint => <TextField label="电话" inputMode="tel" maxLength={32} hint={hint} value={draft.phone} onChange={event => onChange({ ...draft, phone: event.target.value })} />}</Check>
    </>}
  </>
}
