// 进货核对：确认时先建新型号，再存进货单。
import { useMemo, useState, type ReactNode } from 'react'
import { useUnsavedGuard } from '../companySelection'
import { TextField, NumberField } from '../design'
import { shanghaiToday } from '../labDocumentCategory'
import { useCommand } from '../useCommand'
import { useFreshDocument } from './freshDocument'
import { Check, LineEditor, useLinePages } from './LineEditor'
import { blankLine, codeCount, findIssues, learned, LIMITS, linesFrom, linesOf, receiptLines, remaining, reviewTotal, settleModel, type Header, type Line } from './match'
import { readMoney } from './money'
import { ReviewFrame } from './ReviewFrame'
import { stockApi, type DocDetail, type Models, type Receipt } from './stock.api'

export function ReceiptForm({ doc: opened, from, stock, viewer, onFocusPage, onDone }: { doc: DocDetail | null; /** 再进一批、作废重录：原来那张单 */ from?: Receipt; stock: Models; viewer: ReactNode; onFocusPage: (pageNo: number) => void; onDone: (receipt: Receipt) => void }) {
  const { doc, checking, check } = useFreshDocument(opened, 'RECEIPT')
  // 重录：照作废的那张填，不再拿识别结果来对
  const redo = from?.status === 'VOID', read = redo ? null : opened?.recognized ?? null, [models, setModels] = useState(stock.items)
  // 再进一批：合同总金额已经记在第一张单上了
  const [header, setHeader] = useState<Header>(() => from
    ? { party: from.supplier ?? '', contract_no: from.contract_no ?? '', total_amount: redo ? from.total_amount ?? '' : '', touched: ['party', 'contract_no', 'total_amount'] }
    : { party: read?.party_name ?? '', contract_no: read?.contract_no ?? '', total_amount: read?.total_amount ?? '', touched: [] })
  const [lines, setLines] = useState<Line[]>(() => {
    if (redo) return linesOf(from)
    const all = linesFrom(read, models, stock.aliases, 'RECEIPT')
    const rest = from && doc ? remaining(all, doc.used_by.filter(slip => slip.status === 'ACTIVE').flatMap(slip => slip.lines), models) : all
    return rest.length || read ? rest : [blankLine()]
  })
  const pages = useLinePages(lines)
  const [day, setDay] = useState(() => redo ? from.received_on : shanghaiToday()), [note, setNote] = useState(redo ? from.note ?? '' : ''), [touched, setTouched] = useState(false), [problem, setProblem] = useState('')
  const command = useCommand()
  useUnsavedGuard(!!doc || redo || touched)
  const issues = useMemo(() => findIssues(header, lines, models, read, 'RECEIPT'), [header, lines, models, read])
  const sum = reviewTotal(lines, models), codes = codeCount(lines, models)
  const put = (change: Partial<Header>, field: string) => { setTouched(true); setHeader(old => ({ ...old, ...change, touched: [...old.touched, field] })) }

  async function submit() {
    const wrong = !receiptLines(lines, models).length ? '还没有要进货的东西' : !day ? '请填进货日期' : command.uncertain ? '' : await check(header.contract_no)
    if (wrong !== null) setProblem(wrong)
    if (wrong !== '') return
    // 新型号建好一个就换成已有的，进货单没存成再改也不会重复建
    let ready = lines, known = models
    for (;;) {
      const target = ready.find(line => line.target.type === 'NEW')?.target
      if (target?.type !== 'NEW') break
      const { kind, name, manufacturer, unit } = target.model
      if (!kind) return
      const model = await command.run(key => stockApi.createModel({ kind, name: name.trim(), manufacturer: manufacturer.trim(), unit: unit.trim() }, key))
      if (!model) return
      ready = settleModel(ready, target.model, model.model_id)
      known = [...known, model]
      setLines(ready)
      setModels(known)
    }
    const aliases = learned(ready)
    const saved = await command.run(key => stockApi.createReceipt({
      received_on: day, supplier: header.party.trim() || null, contract_no: header.contract_no.trim() || null, total_amount: readMoney(header.total_amount) ?? null, note: note.trim() || null,
      document_id: doc?.document_id ?? null, lines: receiptLines(ready, known), ...(aliases.length ? { aliases } : {}),
    }, key))
    if (saved) onDone(saved)
  }
  return <ReviewFrame document={doc} viewer={viewer} issues={issues} pages={pages} total={sum.total} complete={sum.complete} submitLabel={codes ? `确认进货，生成 ${codes} 个编号` : '确认进货'}
    busy={command.busy || checking} uncertain={command.uncertain} error={command.error || problem} onSubmit={() => { void submit() }}>
    <div className="stock-head">
      <Check path="party" issues={issues}>{hint => <TextField label="供应商" maxLength={128} hint={hint} value={header.party} onChange={event => put({ party: event.target.value }, 'party')} />}</Check>
      <Check path="contract_no" issues={issues}>{hint => <TextField label="合同编号" maxLength={LIMITS.contract_no} hint={hint} value={header.contract_no} onChange={event => put({ contract_no: event.target.value }, 'contract_no')} />}</Check>
      <TextField label="进货日期" type="date" required value={day} onChange={event => { setTouched(true); setDay(event.target.value) }} />
      <Check path="total_amount" issues={issues}>{hint => <NumberField label="合同总金额" unit="元" hint={hint} value={header.total_amount} onChange={event => put({ total_amount: event.target.value }, 'total_amount')} />}</Check>
    </div>
    <LineEditor purpose="RECEIPT" lines={lines} pages={pages} models={models} issues={issues} onFocusPage={onFocusPage} onChange={change => { setTouched(true); setLines(change) }} onModel={model => setModels(old => [...old, model])} />
    <TextField label="备注" maxLength={500} value={note} onChange={event => { setTouched(true); setNote(event.target.value) }} />
  </ReviewFrame>
}
