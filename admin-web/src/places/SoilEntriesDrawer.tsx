// 地块化验值：上面填写或修改一次，下面是填过的，可以停用、恢复，可以展开看修改记录。
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../api/farm'
import { useUnsavedGuard } from '../companySelection'
import { Button, cx, Dialog, Drawer, EmptyState, ErrorState, Loading, NumberField, TextField } from '../design'
import { shanghaiToday } from '../labDocumentCategory'
import { uiError } from '../uiError'
import { placesApi, TRY_AGAIN, useCommand, type SoilEntries, type SoilEntry, type SoilFacts, type Unit } from './places.api'
import { plain } from './UnitDrawer'

type Values = Record<'date' | 'n' | 'p' | 'k' | 'institution', string>
const SAVED = '已保存，最新内容没有读出来。'
const KEYS = ['date', 'n', 'p', 'k', 'institution'] as const
const NUTRIENTS = [['n', 'n_value', '碱解氮', '氮'], ['p', 'p_value', '有效磷', '磷'], ['k', 'k_value', '速效钾', '钾']] as const

const blank = (): Values => ({ date: shanghaiToday(), n: '', p: '', k: '', institution: '' })
const valuesOf = (entry: SoilFacts): Values => ({ date: entry.sampled_on, n: entry.n_value ?? '', p: entry.p_value ?? '', k: entry.k_value ?? '', institution: entry.institution ?? '' })
/** 提交用的写法：去掉空格和小数末尾的零，没填的是 null。 */
const contentOf = (values: Values) => ({
  sampled_on: values.date, n_value: plain(values.n.trim()) || null, p_value: plain(values.p.trim()) || null, k_value: plain(values.k.trim()) || null,
  institution: values.institution.trim() || null,
})
const contentOfEntry = ({ sampled_on, n_value, p_value, k_value, institution }: SoilFacts) => ({ sampled_on, n_value, p_value, k_value, institution })
const same = (a: Values, b: Values) => JSON.stringify(contentOf(a)) === JSON.stringify(contentOf(b))

function problemOf(values: Values): string {
  if (!values.date) return '请选择采样日期。'
  if (values.date > shanghaiToday()) return '采样日期不能晚于今天。'
  if (values.date < '2000-01-01') return '采样日期不能早于 2000 年。'
  const filled = NUTRIENTS.filter(([key]) => values[key].trim())
  if (!filled.length) return '氮、磷、钾至少填一项。'
  for (const [key, , label] of filled) {
    const text = values[key].trim()
    if (!/^\d+(?:\.\d+)?$/.test(text)) return `${label}请填数字。`
    if (Number(text) <= 0) return `${label}要大于 0。`
    if (Number(text) > 10000) return `${label}不能超过 10000。`
    if (!/^\d+(?:\.\d{1,2})?$/.test(text)) return `${label}最多两位小数。`
  }
  return ''
}

const timeFormat = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Shanghai', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })
const timeText = (at: string) => Number.isFinite(Date.parse(at)) ? timeFormat.format(new Date(at)) : ''
/** 这一版改了什么，只写变了的项。 */
function changesOf(before: SoilFacts | null, after: SoilFacts): string[] {
  if (!before) return ['填写']
  const fields = [['sampled_on', '采样日期'], ...NUTRIENTS.map(([, field, label]) => [field, label] as const), ['institution', '检测机构']] as const
  return [
    ...(before.status !== after.status ? [after.status === 'ACTIVE' ? '恢复' : '停用'] : []),
    ...fields.filter(([field]) => before[field] !== after[field]).map(([field, label]) => `${label} ${before[field] ?? '未填'} → ${after[field] ?? '未填'}`),
  ]
}

export default function SoilEntriesDrawer({ client, org, unit, onClose }: { client: FarmClient; org: string; unit: Pick<Unit, 'unit_id' | 'name'>; onClose: () => void }) {
  const [list, setList] = useState<SoilEntries | null>(null)
  const [unread, setUnread] = useState('')
  const [editing, setEditing] = useState<SoilEntry | null>(null), [stopping, setStopping] = useState<SoilEntry | null>(null)
  /** start：表单打开时的内容，用来判断有没有改过。 */
  const [{ start, values }, setForm] = useState(() => { const empty = blank(); return { start: empty, values: empty } })
  const [invalid, setInvalid] = useState('')
  /** 上一次提交是表单，还是恢复哪一条：错误写在那里，结果不明时也只能重发那个。 */
  const [target, setTarget] = useState('')
  const { run, busy, uncertain, error } = useCommand<SoilEntry>(undefined, undefined, target && target !== 'form' ? TRY_AGAIN : undefined)
  const ticket = useRef(0), dateField = useRef<HTMLInputElement>(null)
  /** 只有最后一次读的结果写到界面上；关掉以后的都不写。 */
  const read = useCallback(async () => {
    const mine = ++ticket.current
    const fresh = await placesApi.soilEntries(client, org, unit.unit_id)
    if (mine === ticket.current) { setList(fresh); setUnread('') }
    return fresh
  }, [client, org, unit.unit_id])
  /** notice：存上了但重读失败时写什么。不写明“已保存”，用户会以为没存上又填一遍。 */
  const load = useCallback(async (notice = '') => {
    const mine = ticket.current + 1
    try { await read() } catch (reason) { if (mine === ticket.current) setUnread(notice || uiError(reason, '化验值没有读取成功。')) }
  }, [read])
  useEffect(() => { void load(); return () => { ticket.current += 1 } }, [load])

  const dirty = !same(values, start), locked = busy || uncertain
  useUnsavedGuard(dirty || locked)
  const change = (next: Partial<Values>) => { setInvalid(''); setForm(form => ({ ...form, values: { ...form.values, ...next } })) }
  const reset = (entry: SoilEntry | null) => {
    const next = entry ? valuesOf(entry) : blank()
    setEditing(entry); setForm({ start: next, values: next }); setInvalid(''); setTarget('')
  }
  const mayDrop = () => !dirty || window.confirm('还有没保存的内容，确定放弃吗？')
  const close = () => { if (!locked && (!dirty || window.confirm('还有没保存的内容，确定关闭吗？'))) onClose() }

  /** 别人先改过：换成新版本，自己动过的留着，没动的换成最新；已经是想要的样子就当作存上了。 */
  const settle = async () => {
    const fresh = (await read()).items.find(item => item.entry_id === editing!.entry_id)
    if (!fresh) return undefined
    const latest = valuesOf(fresh)
    const wanted = Object.fromEntries(KEYS.map(key => [key, values[key] === start[key] ? latest[key] : values[key]])) as Values
    setEditing(fresh); setForm({ start: latest, values: wanted })
    return same(wanted, latest) ? fresh : undefined
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || uncertain && target !== 'form') return
    if (!uncertain) {
      const message = problemOf(values)
      setInvalid(message)
      if (message) return
      if (editing && !dirty) return reset(null)
    }
    setTarget('form')
    const content = contentOf(values)
    const result = editing
      ? await run(key => placesApi.updateSoilEntry(client, org, unit.unit_id, editing.entry_id, editing.version, { ...content, status: editing.status }, key), settle)
      : await run(key => placesApi.createSoilEntry(client, org, unit.unit_id, content, key))
    if (result) { reset(null); void load(SAVED) }
  }
  const restore = async (entry: SoilEntry) => {
    setTarget(entry.entry_id)
    const result = await run(key => placesApi.updateSoilEntry(client, org, unit.unit_id, entry.entry_id, entry.version, { ...contentOfEntry(entry), status: 'ACTIVE' }, key),
      async () => (await read()).items.find(item => item.entry_id === entry.entry_id && item.status === 'ACTIVE'))
    if (result) { setTarget(''); void load(SAVED) }
  }

  const message = invalid || (target === 'form' ? error : '')
  return <>
    <Drawer open title={`${unit.name} · 化验值`} onClose={close} closeDisabled={locked} closeOnScrim={false} panelClassName="places-drawer">
      {!list ? unread ? <ErrorState message={unread} onRetry={() => { setUnread(''); void load() }} /> : <Loading /> : <>
        {list.can_edit && <form className="places-form places-soil-form" noValidate aria-label={editing ? '修改化验值' : '填写化验值'} onSubmit={event => { void submit(event) }}>
          <TextField ref={dateField} type="date" label="采样日期" required min="2000-01-01" max={shanghaiToday()} disabled={locked} value={values.date} onChange={event => change({ date: event.target.value })} />
          <div className="places-region">{NUTRIENTS.map(([key, , label]) =>
            <NumberField key={key} label={label} unit="mg/kg" autoComplete="off" disabled={locked} value={values[key]} onChange={event => change({ [key]: event.target.value })} />)}</div>
          <TextField label="检测机构" maxLength={80} placeholder="可不填" disabled={locked} value={values.institution} onChange={event => change({ institution: event.target.value })} />
          {message && <p role="alert" className="places-error">{message}</p>}
          <div className="places-soil-form__foot">
            {editing && <Button disabled={locked} onClick={() => { if (mayDrop()) reset(null) }}>取消</Button>}
            <Button variant="primary" type="submit" loading={busy && target === 'form'} disabled={locked && target !== 'form'}>保存</Button>
          </div>
        </form>}
        {unread && <p role="status" className="places-notice">{unread}<Button variant="text" size="sm" disabled={locked} onClick={() => { void load(unread) }}>重新读取</Button></p>}
        {list.items.length > 0 ? <ul className="places-rows places-entries">{list.items.map(entry => {
          const active = entry.status === 'ACTIVE', current = entry.entry_id === editing?.entry_id, mine = target === entry.entry_id
          return <li key={entry.entry_id} className={cx(!active && 'is-stopped', current && 'is-editing')} aria-current={current || undefined}>
            <div className="places-entry">
              <div className="places-entry__values ds-num"><strong>{entry.sampled_on}</strong>{NUTRIENTS.map(([key, field, , short]) => <span key={key}>{`${short} ${entry[field] ?? '—'}`}</span>)}</div>
              {list.can_edit && !current && <div className="places-entry__actions">{active ? <>
                <Button variant="text" size="sm" aria-label={`修改 ${entry.sampled_on} 的化验值`} disabled={locked} onClick={() => { if (mayDrop()) { reset(entry); dateField.current?.focus() } }}>修改</Button>
                <Button variant="text" size="sm" aria-label={`停用 ${entry.sampled_on} 的化验值`} disabled={locked} onClick={() => setStopping(entry)}>停用</Button>
              </> : <Button variant="text" size="sm" aria-label={`恢复 ${entry.sampled_on} 的化验值`} loading={busy && mine} disabled={locked && !mine} onClick={() => { void restore(entry) }}>恢复</Button>}</div>}
            </div>
            {entry.institution && <p>{entry.institution}</p>}
            {mine && error && <p role="alert" className="places-error">{error}</p>}
            {entry.history.length > 0 && <details className="places-soil"><summary>修改记录</summary><ol>{entry.history.map(item => <li key={item.version}>
              <span className="places-muted ds-num">{[timeText(item.at), item.actor_name].filter(Boolean).join(' ')}</span>
              {changesOf(item.before, item.after).map(text => <span key={text}>{text}</span>)}
            </li>)}</ol></details>}
          </li>
        })}</ul> : !list.can_edit && <EmptyState title="还没有化验值" />}
      </>}
    </Drawer>
    {stopping && <StopEntryDialog client={client} org={org} unitId={unit.unit_id} entry={stopping} read={read} onSaved={() => { setStopping(null); void load(SAVED) }} onClose={() => setStopping(null)} />}
  </>
}

function StopEntryDialog({ client, org, unitId, entry: opened, read, onSaved, onClose }: { client: FarmClient; org: string; unitId: string; entry: SoilEntry; read: () => Promise<SoilEntries>; onSaved: () => void; onClose: () => void }) {
  const [entry, setEntry] = useState(opened)
  const { run, busy, uncertain, error } = useCommand<SoilEntry>(key => placesApi.updateSoilEntry(client, org, unitId, entry.entry_id, entry.version, { ...contentOfEntry(entry), status: 'INACTIVE' }, key), async () => {
    const found = (await read()).items.find(item => item.entry_id === entry.entry_id)
    if (found) setEntry(found)
    return found?.status === 'INACTIVE' ? found : undefined
  }, TRY_AGAIN)
  const locked = busy || uncertain
  useUnsavedGuard(locked)
  return <Dialog open role="alertdialog" title={`停用 ${entry.sampled_on} 的化验值`} onClose={onClose} closeDisabled={locked}
    footer={<><Button disabled={locked} onClick={onClose}>取消</Button>
      <Button variant="danger" loading={busy} onClick={() => { void run().then(result => { if (result) onSaved() }) }}>停用</Button></>}>
    <p>停用后不再显示这组数，随时可以恢复。</p>
    {error && <p role="alert" className="places-error">{error}</p>}
  </Dialog>
}
