// 进货核对：确认时先建新型号，再存进货单。
import { useMemo, useRef, useState, type ReactNode } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { TextField, NumberField } from '../design'
import { useCommand } from '../useCommand'
import { Check, LineEditor } from './LineEditor'
import { blankLine, codeCount, findIssues, learned, LIMITS, linesFrom, MAX_LINES, modelKey, priced, receiptLines, remaining, type Header, type Line } from './match'
import { readMoney, sumLines } from './money'
import { ReviewFrame } from './ReviewFrame'
import { stockApi, today, type DocDetail, type Models, type Receipt } from './stock.api'

export function ReceiptForm({ doc, again, stock, viewer, onFocusPage, onDone }: { doc: DocDetail | null; again: boolean; stock: Models; viewer: ReactNode; onFocusPage: (pageNo: number) => void; onDone: (receipt: Receipt) => void }) {
  const read = doc?.recognized ?? null, models = stock.items
  // 再进一批：合同总金额已经记在第一张单上了
  const [header, setHeader] = useState<Header>(() => ({ party: read?.party_name ?? '', contract_no: read?.contract_no ?? '', total_amount: again ? '' : read?.total_amount ?? '', touched: again ? ['total_amount'] : [] }))
  const [lines, setLines] = useState<Line[]>(() => {
    const all = linesFrom(read, models, stock.aliases, 'RECEIPT')
    const rest = again && doc ? remaining(all, doc.used_by.filter(slip => slip.status === 'ACTIVE').flatMap(slip => slip.lines), models) : all
    return rest.length || read ? rest : [blankLine()]
  })
  const [day, setDay] = useState(today), [note, setNote] = useState(''), [touched, setTouched] = useState(false), [problem, setProblem] = useState('')
  const command = useCommand(), created = useRef(new Map<string, string>())
  useUnsavedGuard(!!doc || touched)
  const issues = useMemo(() => findIssues(header, lines, models, read, 'RECEIPT'), [header, lines, models, read])
  const sum = sumLines(priced(lines)), whole = sum.complete && !lines.some(line => line.target.type === 'BUNDLE'), codes = codeCount(lines, models)
  const put = (change: Partial<Header>, field: string) => { setTouched(true); setHeader(old => ({ ...old, ...change, touched: [...old.touched, field] })) }

  async function submit() {
    const counted = receiptLines(lines, models, created.current)
    setProblem(!counted.length ? '还没有要进货的东西' : counted.length > MAX_LINES ? `一张单最多 ${MAX_LINES} 行，请分成两张` : !day ? '请填进货日期' : '')
    if (!counted.length || counted.length > MAX_LINES || !day) return
    for (const { target } of lines) {
      if (target.type !== 'NEW' || created.current.has(modelKey(target.model))) continue
      const { kind, name, manufacturer, unit } = target.model
      if (!kind) return
      const model = await command.run(key => stockApi.createModel({ kind, name: name.trim(), manufacturer: manufacturer.trim(), unit: unit.trim() }, key))
      if (!model) return
      created.current.set(modelKey(target.model), model.model_id)
    }
    const aliases = learned(lines, created.current)
    const saved = await command.run(key => stockApi.createReceipt({
      received_on: day, supplier: header.party.trim() || null, contract_no: header.contract_no.trim() || null, total_amount: readMoney(header.total_amount) ?? null, note: note.trim() || null,
      document_id: doc?.document_id ?? null, lines: receiptLines(lines, models, created.current), ...(aliases.length ? { aliases } : {}),
    }, key))
    if (saved) onDone(saved)
  }
  return <ReviewFrame document={doc} viewer={viewer} issues={issues} total={sum.total} complete={whole} submitLabel={codes ? `确认进货，生成 ${codes} 个编号` : '确认进货'}
    busy={command.busy} uncertain={command.uncertain} error={command.error || problem} onSubmit={() => { void submit() }}>
    <div className="stock-head">
      <Check path="party" issues={issues}>{hint => <TextField label="供应商" maxLength={128} hint={hint} value={header.party} onChange={event => put({ party: event.target.value }, 'party')} />}</Check>
      <Check path="contract_no" issues={issues}>{hint => <TextField label="合同编号" maxLength={LIMITS.contract_no} hint={hint} value={header.contract_no} onChange={event => put({ contract_no: event.target.value }, 'contract_no')} />}</Check>
      <TextField label="进货日期" type="date" required value={day} onChange={event => { setTouched(true); setDay(event.target.value) }} />
      <Check path="total_amount" issues={issues}>{hint => <NumberField label="合同总金额" unit="元" hint={hint} value={header.total_amount} onChange={event => put({ total_amount: event.target.value }, 'total_amount')} />}</Check>
    </div>
    <LineEditor purpose="RECEIPT" lines={lines} models={models} issues={issues} onFocusPage={onFocusPage} onChange={change => { setTouched(true); setLines(change) }} />
    <TextField label="备注" maxLength={500} value={note} onChange={event => { setTouched(true); setNote(event.target.value) }} />
  </ReviewFrame>
}
