// 核对页的明细：每行一个型号、数量、单价；新型号和套装在行里当场填；不计入库存的单独列在下面。
import { useRef, useState, type ReactNode } from 'react'
import { Button, Dialog, IconButton, NumberField, PAGE_SIZES, Pagination, Select, Textarea, TextField } from '../design'
import { blankLine, editLine, suggestModel, unitOf, usable, type Issue, type Line, type ModelDraft } from './match'
import { moneyText, quantityText } from './money'
import { useCommand } from '../useCommand'
import { isDevice, KINDS, stockApi, type Kind, type Model, type Purpose } from './stock.api'

const kindOptions = Object.entries(KINDS).map(([value, label]) => ({ value, label }))
export const modelLabel = (model: Pick<Model, 'name' | 'manufacturer'>) => model.manufacturer ? `${model.name} · ${model.manufacturer}` : model.name
const modelOptions = (models: Model[], purpose: Purpose, keep = '') => models.filter(model => usable(model, purpose) || model.model_id === keep).map(model => ({ value: model.model_id, label: modelLabel(model) + (model.status === 'DISABLED' ? '（停用）' : '') }))

/** 要人看的地方：标黄并写一句是什么。data-check 用来把光标带过去。 */
export function Check({ path, issues, children }: { path: string; issues: Issue[]; children: (hint: string) => ReactNode }) {
  const issue = issues.find(item => item.path === path)
  return <div className="stock-field" data-path={path} data-check={issue ? issue.stop ? 'stop' : 'look' : undefined}>{children(issue?.text ?? '')}</div>
}

/** 单据上这一行原来怎么写的。 */
function sourceText(line: Line): string {
  const source = line.source
  return source ? [source.name || '（品名看不清）', source.quantity !== null && quantityText(source.quantity) + (source.unit ?? ''), source.amount && moneyText(source.amount)].filter(Boolean).join('　') : ''
}

/** 明细分页。lines 在表单手里，翻页不会丢掉填了一半的；reveal 翻到某一行所在的页，那一行刚加上也行。 */
export type LinePages = { keys: string[]; page: number; size: number; sizes: readonly number[]; reveal: (key: string) => void; turn: (page: number) => void; resize: (size: number) => void }
export function useLinePages(lines: Line[]): LinePages {
  const [at, setAt] = useState<string | number>(1), [wanted, setSize] = useState(PAGE_SIZES[0]), last = useRef(1)
  const keys = lines.filter(line => line.target.type !== 'SKIP').map(line => line.key), found = typeof at === 'string' ? keys.indexOf(at) : -1
  // 超过 7 页翻页条会带上“跳到第几页”，那是个表单，不能放进核对页的表单里：行很多时不给小的那几档
  const enough = PAGE_SIZES.filter(item => keys.length <= item * 7), sizes = enough.length ? enough : [Math.ceil(keys.length / 7)], size = sizes.includes(wanted) ? wanted : sizes[0]
  // 那一行去掉了：留在原来的页
  const page = Math.min(Math.max(1, Math.ceil(keys.length / size)), typeof at === 'number' ? at : found >= 0 ? Math.floor(found / size) + 1 : last.current)
  last.current = page
  return { keys, page, size, sizes, reveal: setAt, turn: setAt, resize: next => { setAt(keys[(page - 1) * size] ?? 1); setSize(next) } }
}

export function LineEditor({ purpose, lines, pages, models, issues, onChange, onFocusPage, onModel, extra }: {
  purpose: Purpose; lines: Line[]; pages: LinePages; models: Model[]; issues: Issue[]
  onChange: (change: (lines: Line[]) => Line[]) => void
  /** 光标到了某一行：原图换到那一页。 */
  onFocusPage?: (pageNo: number) => void
  /** 进货：一套里有还没建过的型号，当场建好就加进来。 */
  onModel?: (model: Model) => void
  /** 出库：这一行挑了哪几台。 */
  extra?: (line: Line) => ReactNode
}) {
  const edit = (line: Line, change: Partial<Line>, field: string) => onChange(all => editLine(all, line.key, change, field))
  const [making, setMaking] = useState<((model: Model) => void) | null>(null)
  const root = useRef<HTMLDivElement>(null), { page, size } = pages
  const turn = (next: number) => { pages.turn(next); root.current?.scrollIntoView?.({ block: 'start' }) }
  const add = () => { const line = blankLine(); onChange(all => [...all, line]); pages.reveal(line.key) }
  const counted = lines.filter(line => line.target.type !== 'SKIP'), shown = counted.slice((page - 1) * size, page * size), skipped = lines.filter(line => line.target.type === 'SKIP')
  const choose = (line: Line, value: string) => edit(line, {
    target: value === 'NEW' ? { type: 'NEW', model: suggestModel(line.source) }
      : value === 'BUNDLE' ? { type: 'BUNDLE', items: [{ model_id: '', quantity: '1' }] }
        : value === 'SKIP' ? { type: 'SKIP' } : value ? { type: 'MODEL', model_id: value } : { type: 'UNSET' },
    pinned: [], excluded: [], replaces: {}, unpaired: [],
  }, 'target')

  return <div className="stock-lines" ref={root}>
    {['pages', 'lines'].map(path => issues.find(issue => issue.path === path)).map(issue => issue && <p key={issue.path} className="stock-notice" data-tone="warn">{issue.text}</p>)}
    {issues.filter(issue => issue.path === 'count').map(issue => <p key={issue.path} className="stock-notice" data-tone="warn" data-path={issue.path} data-check="stop" tabIndex={-1}>{issue.text}</p>)}
    {shown.map(line => {
      const { target } = line, model = target.type === 'MODEL' ? models.find(item => item.model_id === target.model_id) : undefined
      const kind = target.type === 'NEW' ? target.model.kind : model?.kind, unit = target.type === 'BUNDLE' ? '套' : target.type === 'NEW' ? target.model.unit : model?.unit ?? line.source?.unit ?? ''
      const raw = sourceText(line)
      return <article key={line.key} data-line={line.key} className="stock-line" aria-label={line.source?.name || model?.name || '一行明细'} onFocus={() => { if (line.source) onFocusPage?.(line.source.page_no) }}>
        {raw && <p className="stock-line__raw">{raw}</p>}
        <div className="stock-line__main">
          <Check path={`${line.key}.target`} issues={issues}>{hint => <Select label="型号" placeholder="请选择" hint={hint} value={target.type === 'MODEL' ? target.model_id : target.type === 'UNSET' ? '' : target.type}
            options={[
              ...(purpose === 'RECEIPT' ? [{ value: 'NEW', label: line.source?.name ? `新建“${line.source.name}”` : '新建型号' }] : []),
              ...modelOptions(models, purpose, model?.model_id),
              ...(line.source ? [{ value: 'BUNDLE', label: '这是一套' }, { value: 'SKIP', label: '不计入库存' }] : []),
            ]} onChange={event => choose(line, event.target.value)} />}</Check>
          <Check path={`${line.key}.quantity`} issues={issues}>{hint => <NumberField label="数量" unit={unit} hint={hint} value={line.quantity} onChange={event => edit(line, { quantity: event.target.value }, 'quantity')} />}</Check>
          {target.type !== 'BUNDLE' && <Check path={`${line.key}.unit_price`} issues={issues}>{hint => <NumberField label="单价" unit="元" hint={hint} value={line.unit_price} onChange={event => edit(line, { unit_price: event.target.value }, 'unit_price')} />}</Check>}
          {!line.source && <IconButton label="去掉这一行" icon="×" onClick={() => onChange(all => all.filter(item => item.key !== line.key))} />}
        </div>
        {target.type === 'NEW' && <NewModelFields model={target.model} onChange={next => edit(line, { target: { type: 'NEW', model: next } }, 'target')} />}
        {target.type === 'BUNDLE' && <div className="stock-bundle">
          {target.items.map((item, index) => {
            const part = models.find(row => row.model_id === item.model_id), put = (next: Partial<typeof item>) => edit(line, { target: { type: 'BUNDLE', items: target.items.map((row, at) => at === index ? { ...row, ...next } : row) } }, 'target')
            return <div key={index} className="stock-bundle__row">
              <Select label="一套里有" placeholder="请选择" options={[...(onModel ? [{ value: 'NEW', label: '新建型号' }] : []), ...modelOptions(models, purpose, item.model_id)]} value={item.model_id}
                onChange={event => { if (event.target.value === 'NEW') setMaking(() => (model: Model) => { onModel?.(model); put({ model_id: model.model_id }) }); else put({ model_id: event.target.value }) }} />
              <NumberField label="几个" unit={part?.unit} value={item.quantity} onChange={event => put({ quantity: event.target.value })} />
              {target.items.length > 1 && <IconButton label="去掉这一种" icon="×" onClick={() => edit(line, { target: { type: 'BUNDLE', items: target.items.filter((_, at) => at !== index) } }, 'target')} />}
            </div>
          })}
          <Button size="sm" onClick={() => edit(line, { target: { type: 'BUNDLE', items: [...target.items, { model_id: '', quantity: '1' }] } }, 'target')}>再加一种</Button>
        </div>}
        {purpose === 'RECEIPT' && kind && isDevice(kind) && target.type !== 'BUNDLE' && <details className="stock-serials" open={line.serials !== '' || undefined}>
          <summary>厂家序列号</summary>
          <Check path={`${line.key}.serials`} issues={issues}>{hint => <Textarea label="一行一个" hint={hint} rows={3} value={line.serials} onChange={event => edit(line, { serials: event.target.value }, 'serials')} />}</Check>
        </details>}
        {extra?.(line)}
      </article>
    })}
    <Pagination className="stock-pager" label="明细" unit="行" page={page} pageSize={size} total={counted.length} sizes={pages.sizes} onPage={turn} onPageSize={pages.resize} />
    <div><Button onClick={add}>加一行</Button></div>
    {skipped.length > 0 && <section className="stock-skipped" aria-label="没有计入库存">
      <h3>没有计入库存</h3>
      <ul>{skipped.map(line => <li key={line.key}><span>{sourceText(line)}</span><Button size="sm" onClick={() => { edit(line, { target: { type: 'UNSET' } }, 'target'); pages.reveal(line.key) }}>计入</Button></li>)}</ul>
    </section>}
    {making && <NewModelDialog onClose={() => setMaking(null)} onMade={model => { setMaking(null); making(model) }} />}
  </div>
}

function NewModelDialog({ onClose, onMade }: { onClose: () => void; onMade: (model: Model) => void }) {
  const [draft, setDraft] = useState<ModelDraft>(() => suggestModel(null)), command = useCommand<Model>(), locked = command.busy || command.uncertain
  const { kind } = draft, name = draft.name.trim(), unit = draft.unit.trim()
  const save = async () => { if (!kind) return; const model = await command.run(key => stockApi.createModel({ kind, name, manufacturer: draft.manufacturer.trim(), unit }, key)); if (model) onMade(model) }
  return <Dialog open size="md" title="新建型号" onClose={onClose} closeOnScrim={false} closeDisabled={locked}
    footer={<><Button disabled={locked} onClick={onClose}>取消</Button><Button variant="primary" loading={command.busy} disabled={!kind || !name || !unit} onClick={() => { void save() }}>建好</Button></>}>
    <fieldset className="stock-fields" disabled={locked}><NewModelFields model={draft} onChange={setDraft} /></fieldset>
    {command.error && <p role="alert" className="stock-error">{command.error}</p>}
  </Dialog>
}

function NewModelFields({ model, onChange }: { model: ModelDraft; onChange: (model: ModelDraft) => void }) {
  return <div className="stock-new" role="group" aria-label="新型号">
    <Select label="类别" placeholder="请选择" options={kindOptions} value={model.kind} onChange={event => { const kind = event.target.value as Kind; onChange({ ...model, kind, unit: model.unit || unitOf(kind) }) }} />
    <TextField label="名称" maxLength={128} value={model.name} onChange={event => onChange({ ...model, name: event.target.value })} />
    <TextField label="厂家" maxLength={128} value={model.manufacturer} onChange={event => onChange({ ...model, manufacturer: event.target.value })} />
    <TextField label="单位" maxLength={16} value={model.unit} onChange={event => onChange({ ...model, unit: event.target.value })} />
  </div>
}
