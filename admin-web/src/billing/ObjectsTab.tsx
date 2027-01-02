import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { confirmLeave, useUnsavedGuard } from '../companySelection'
import { Button, Dialog, EmptyState, ErrorState, ListFrame, Loading, NumberField, Pill, Select, Table, Textarea, compareValues, timeValue, useListView, useToast, type TableColumn } from '../design'
import { createCommandKeys } from '../insurers/model'
import { billingErrorUncertain, newKey, shanghaiDay } from './billing.api'
import {
  MEASURE_TEXT, UNIT_TYPE_TEXT, fetchCategories, fetchObjects, fetchTenants, manyStations, membershipErrorText, saveObject, unitNames, unitsOf,
  type AreaUnit, type Category, type CompanyUnit, type ObjectPayload, type ObjectsData, type TenantRow,
} from './membership.api'

type CommandKeys = ReturnType<typeof createCommandKeys>
interface Draft { category: string; area: string; unit: AreaUnit }

const AREA_RE = /^\d{1,9}(\.\d{1,4})?$/
const REASON_RE = /^[^\p{Cc}]{1,200}$/u
const AREA_UNITS = (['MU', 'SQM', 'HA'] as const).map(value => ({ value, label: MEASURE_TEXT[value] }))
const monthDay = (at: string | null) => at && Number.isFinite(Date.parse(at)) ? shanghaiDay(new Date(at)).slice(5) : ''
const companyName = (row: TenantRow) => row.organization_name || row.tenant_id

function draftOf(unit: CompanyUnit, categories: Category[]): Draft {
  if (unit.billing) return { category: unit.billing.category_code, area: unit.billing.area_value, unit: unit.billing.area_unit }
  const suggested = categories.find(item => item.category_code === unit.suggested_category && item.enabled)
  return { category: suggested?.category_code ?? '', area: '', unit: suggested?.unit_measure ?? 'MU' }
}
/** 草稿能算出的单元数；没填完或填错时为 null。 */
function draftUnits(draft: Draft, categories: Category[]): number | null {
  const kind = categories.find(item => item.category_code === draft.category)
  const area = draft.area.trim()
  if (!kind || !AREA_RE.test(area) || Number(area) <= 0) return null
  return unitsOf(Number(area), draft.unit, Number(kind.unit_size), kind.unit_measure)
}
const equalDraft = (a: Draft, b: Draft) => a.category === b.category && a.unit === b.unit && a.area === b.area
const sameDraft = (a: Draft, b: Draft) => a.category === b.category && a.unit === b.unit && Number(a.area) === Number(b.area) && a.area.trim() !== ''

/** 核定到哪一步。停用的塘不算“未核定”，和顶上的个数、公司下拉里的个数同口径。 */
type Stage = 'TODO' | 'DONE' | 'RETIRED' | 'OFF'
const STAGES: Array<{ value: Stage; label: string }> = [{ value: 'TODO', label: '未核定' }, { value: 'DONE', label: '已核定' }, { value: 'RETIRED', label: '已停用' }, { value: 'OFF', label: '塘/地块已停用、没核定' }]
const stageOf = (unit: CompanyUnit): Stage => unit.billing ? unit.billing.status === 'RETIRED' ? 'RETIRED' : 'DONE' : unit.status === 'ACTIVE' ? 'TODO' : 'OFF'
const areaId = (unitId: string) => `billing-area-${unitId}`

/** 保存核定：确认内容 + 必填原因。 */
function SaveObjectDialog({ orgId, unit, name, draft, categories, keys, onClose, onSaved, onUncertain }: { orgId: string; unit: CompanyUnit; name: string; draft: Draft; categories: Category[]; keys: CommandKeys; onClose: () => void; onSaved: () => void; onUncertain: () => void }) {
  const toast = useToast()
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const kind = categories.find(item => item.category_code === draft.category)
  const units = draftUnits(draft, categories)

  async function save() {
    if (busy) return
    const text = reason.trim()
    if (!REASON_RE.test(text)) { setError('请填写原因'); return }
    const payload: ObjectPayload = {
      category_code: draft.category, area_value: draft.area.trim(), area_unit: draft.unit,
      reason: text, expected_version: unit.billing?.version ?? 0,
    }
    const slot = `object:${orgId}:${unit.unit_id}`
    const key = keys.keyFor(slot, payload)
    setBusy(true); setError('')
    try {
      await saveObject(orgId, unit.unit_id, payload, key)
      keys.settle(slot)
      toast.show({ message: `“${name}”已核定`, tone: 'ok' })
      onSaved()
    } catch (reason) {
      if (billingErrorUncertain(reason)) onUncertain()
      else keys.settle(slot)
      setError(membershipErrorText(reason))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onClose={() => { if (!busy) onClose() }} closeDisabled={busy} title={`保存核定 · ${name}`}
      footer={<><Button onClick={onClose} disabled={busy}>取消</Button><Button variant="primary" loading={busy} onClick={() => void save()}>保存</Button></>}>
      <form className="billing-form" onSubmit={event => { event.preventDefault(); void save() }}>
        <p className="billing-muted">{`${kind?.name ?? draft.category} · ${draft.area.trim()} ${MEASURE_TEXT[draft.unit]} · ${units ?? '—'} 个单元`}</p>
        <Textarea label="原因" required value={reason} maxLength={200} hint="每次改动都留记录。" onChange={event => { setReason(event.target.value); setError('') }} />
      </form>
      {error && <p className="billing-error" role="alert">{error}</p>}
    </Dialog>
  )
}

/** 一家公司的塘和地块：逐行核定计费类别和面积。 */
function CompanyObjects({ orgId, name, categories }: { orgId: string; name: string; categories: Category[] }) {
  const [state, setState] = useState<{ data: ObjectsData | null; error: string }>({ data: null, error: '' })
  const [attempt, setAttempt] = useState(0)
  const [drafts, setDrafts] = useState<Record<string, Draft>>({})
  const [saving, setSaving] = useState<CompanyUnit | null>(null)
  const keys = useRef(createCommandKeys(newKey))
  /** 上次读到的服务端值（草稿起点），用来判断哪些行有没保存的改动。 */
  const baseline = useRef<Record<string, Draft>>({})
  /** 刚保存的那一行：重读后换成服务端的新值。 */
  const justSaved = useRef<string | null>(null)
  const reload = useCallback(() => setAttempt(value => value + 1), [])
  useEffect(() => {
    let alive = true
    setState(prior => ({ ...prior, error: '' }))
    fetchObjects(orgId)
      .then(data => {
        if (!alive) return
        setState({ data, error: '' })
        const fresh = Object.fromEntries(data.items.map(unit => [unit.unit_id, draftOf(unit, categories)]))
        const prior = baseline.current, saved = justSaved.current
        // 别的行没保存的改动保留，不因为保存一行就被冲掉
        setDrafts(current => Object.fromEntries(Object.entries(fresh).map(([id, draft]) => {
          const mine = current[id]
          const dirty = mine && prior[id] && !equalDraft(mine, prior[id])
          return [id, dirty && id !== saved ? mine : draft]
        })))
        baseline.current = fresh
        justSaved.current = null
      })
      .catch(reason => { if (alive) setState(prior => ({ ...prior, error: membershipErrorText(reason) })) })
    return () => { alive = false }
  }, [orgId, attempt, categories])

  // 没核定的在前，再按基地、名称排；只看存下来的结果，填到一半的行不会跳走
  const rows = useMemo(() => (state.data?.items ?? []).filter(unit => unit.unit_type === 'POND' || unit.unit_type === 'FIELD' || unit.billing)
    .sort((a, b) => Number(stageOf(b) === 'TODO') - Number(stageOf(a) === 'TODO') || compareValues(a.station_name, b.station_name, 'asc') || compareValues(a.name, b.name, 'asc')), [state.data])
  const sites = useMemo(() => manyStations(rows), [rows]), names = useMemo(() => unitNames(rows), [rows])
  const nameOf = (unit: CompanyUnit) => names.get(unit.unit_id) ?? unit.name
  const list = useListView(state.data && rows, {
    id: 'billing.objects', scope: orgId, natural: '没核定的在前', text: row => [sites ? row.station_name : null, row.name],
    filters: {
      stage: { all: '全部', label: '核定状态', kind: 'chips', of: stageOf, options: STAGES.filter(({ value }) => value === 'TODO' || value === 'DONE' || rows.some(row => stageOf(row) === value)) },
      ...(sites ? { station: { all: '全部基地', of: (row: CompanyUnit) => row.station_name } } : {}),
      ...(new Set(rows.map(row => row.unit_type)).size > 1 ? { type: { all: '全部类型', of: (row: CompanyUnit) => row.unit_type, text: (type: string) => UNIT_TYPE_TEXT[type] ?? type } } : {}),
    },
    sorts: { name: { label: '名称', of: row => row.name }, station: { label: '基地', of: row => row.station_name }, status: { label: '核定时间', of: row => timeValue(row.billing?.verified_at), first: 'desc' } },
  })
  // 没保存的改动可能在别的页，或被筛掉了
  const unsaved = rows.filter(unit => {
    const mine = drafts[unit.unit_id], saved = draftOf(unit, categories)
    return mine && !equalDraft(mine, saved) && !sameDraft(mine, saved)
  })
  useUnsavedGuard(unsaved.length > 0)
  const shown = new Set(list.rows.map(unit => unit.unit_id)), away = unsaved.filter(unit => !shown.has(unit.unit_id))
  function nextUnsaved() {
    // 从这一页往后找，到底了再从头，连着点能把每一处都走到
    const place = new Map(list.matched.map((unit, index) => [unit.unit_id, index]))
    const here = place.get(list.rows.at(-1)?.unit_id ?? '') ?? -1, at = (unit: CompanyUnit) => place.get(unit.unit_id) ?? Infinity
    const queue = [...away].sort((a, b) => at(a) === at(b) ? 0 : at(a) - at(b))
    setTarget((queue.find(unit => at(unit) > here) ?? queue[0]).unit_id)
  }
  const [target, setTarget] = useState('')
  useEffect(() => {
    if (!target) return
    if (shown.has(target)) { document.getElementById(areaId(target))?.focus(); setTarget('') }
    else if (list.matched.some(unit => unit.unit_id === target)) list.reveal(unit => unit.unit_id === target)
    else if (list.active) list.clear()
    else setTarget('')
  })
  const { data, error } = state
  if (!data) return error ? <ErrorState title="塘和地块读取失败" message={error} onRetry={reload} retryLabel="重新读取" /> : <Loading label="正在读取塘和地块…" />

  const options = (current: string) => categories
    .filter(item => item.enabled || item.category_code === current)
    .map(item => ({ value: item.category_code, label: item.name, disabled: !item.enabled }))
  const draftFor = (unit: CompanyUnit) => drafts[unit.unit_id] ?? draftOf(unit, categories)
  const setDraft = (unit: CompanyUnit, patch: Partial<Draft>) => setDrafts(prior => ({ ...prior, [unit.unit_id]: { ...draftFor(unit), ...patch } }))
  // 和 8081 的 unverified_count 同口径：只算在用的塘和地块
  const unverified = rows.filter(unit => stageOf(unit) === 'TODO').length

  const columns: TableColumn<CompanyUnit>[] = [
    { key: 'name', title: '名称', minWidth: 110, truncate: true },
    ...(sites ? [{ key: 'station', title: '基地', minWidth: 110, truncate: true, render: (row: CompanyUnit) => row.station_name ?? '—' }] : []),
    { key: 'type', title: '类型', width: 70, render: row => UNIT_TYPE_TEXT[row.unit_type] ?? row.unit_type },
    { key: 'reported', title: '公司自报', width: 110, render: row => row.area_value ? `${row.area_value} ${row.area_unit ?? ''}`.trim() : <span className="billing-faint">没填</span> },
    { key: 'suggested', title: '建议', width: 90, render: row => <span className="billing-faint">{categories.find(item => item.category_code === row.suggested_category)?.name ?? '—'}</span> },
    { key: 'category', title: '计费类别', width: 150, render: row => (
      <Select label={`${nameOf(row)}的计费类别`} fieldClassName="billing-cell-field" placeholder="请选择" value={draftFor(row).category}
        options={options(draftFor(row).category)} onChange={event => setDraft(row, { category: event.target.value })} />) },
    { key: 'area', title: '核定面积', width: 120, render: row => (
      <NumberField id={areaId(row.unit_id)} label={`${nameOf(row)}的核定面积`} fieldClassName="billing-cell-field" value={draftFor(row).area}
        onChange={event => setDraft(row, { area: event.target.value })} />) },
    { key: 'unit', title: '单位', width: 110, render: row => (
      <Select label={`${nameOf(row)}的面积单位`} fieldClassName="billing-cell-field" value={draftFor(row).unit} options={AREA_UNITS}
        onChange={event => setDraft(row, { unit: event.target.value as AreaUnit })} />) },
    { key: 'units', title: '单元数', width: 80, align: 'right', render: row => String(draftUnits(draftFor(row), categories) ?? '—') },
    { key: 'status', title: '状态', width: 130, render: row => !row.billing ? <Pill tone="neutral">未核定</Pill>
      : row.billing.status === 'RETIRED' ? <Pill tone="neutral">已停用</Pill>
        : <Pill tone="ok">{`已核定 ${monthDay(row.billing.verified_at)}`.trim()}</Pill> },
    { key: 'actions', title: '操作', width: 90, render: row => {
      const draft = draftFor(row)
      // 已停用的行再保存会改回“已核定”（收费服务不带 retired 即 VERIFIED），所以按钮叫“重新启用”
      const retired = row.billing?.status === 'RETIRED'
      const ready = draftUnits(draft, categories) != null && (retired || !(row.billing && sameDraft(draft, draftOf(row, categories))))
      const label = retired ? '重新启用' : '保存'
      return <Button size="sm" aria-label={`${label}${nameOf(row)}`} disabled={!ready} onClick={() => setSaving(row)}>{label}</Button>
    } },
  ]

  return (
    <div className="billing-stack">
      <div className="billing-row">
        <h2 className="billing-subtitle">{name}</h2>
        <span className="billing-actions">
          {away.length > 0 && <><span className="billing-unsaved" role="status">{`${list.active ? '别的页或没筛出来的' : '别的页'}还有 ${away.length} 处没保存`}</span><Button size="sm" onClick={nextUnsaved}>翻过去</Button></>}
          <span className="billing-muted">{`${rows.length} 个单元 · ${unverified} 个未核定`}</span>
        </span>
      </div>
      {error && <p className="billing-error" role="alert">{error}</p>}
      <ListFrame list={list} label="塘和地块" unit="个" search={sites ? '塘名、地块名、基地' : '塘名、地块名'} empty="这家公司还没有塘或地块。">
        <Table columns={columns} rows={list.rows} rowKey="unit_id" caption={`${name}的塘和地块`} list={list} />
      </ListFrame>
      {data.unmatched.length > 0 && (
        <p className="billing-warn">{`收费服务里还有 ${data.unmatched.length} 个对象在农事数据里已经找不到：${data.unmatched.map(item => item.display_name).join('、')}`}</p>
      )}
      <p className="billing-muted">保存时要填原因；每次改动都留记录。不足一个单元向上取整，最少 1 单元。地块在同一张表里核定，类别由平台选“种菜”或“种果树”。</p>
      {saving && <SaveObjectDialog orgId={orgId} unit={saving} name={nameOf(saving)} draft={draftFor(saving)} categories={categories} keys={keys.current}
        onClose={() => setSaving(null)} onUncertain={reload} onSaved={() => { justSaved.current = saving.unit_id; setSaving(null); reload() }} />}
    </div>
  )
}

/** “面积核定”：选公司 → 逐个塘和地块核定计费类别和面积。 */
export default function ObjectsTab() {
  const [state, setState] = useState<{ tenants: TenantRow[]; categories: Category[] } | null>(null)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [orgId, setOrgId] = useState('')
  useEffect(() => {
    let alive = true
    setError('')
    Promise.all([fetchTenants(), fetchCategories()])
      .then(([tenants, categories]) => { if (alive) setState({ tenants, categories }) })
      .catch(reason => { if (alive) setError(membershipErrorText(reason)) })
    return () => { alive = false }
  }, [attempt])

  if (!state) return error ? <ErrorState title="公司读取失败" message={error} onRetry={() => setAttempt(value => value + 1)} retryLabel="重新读取" /> : <Loading label="正在读取公司…" />
  const tenant = state.tenants.find(row => row.tenant_id === orgId)
  const options = [...state.tenants]
    .sort((a, b) => companyName(a).localeCompare(companyName(b), 'zh'))
    .map(row => ({ value: row.tenant_id, label: row.unverified_count ? `${companyName(row)}（${row.unverified_count} 个未核定）` : companyName(row) }))
  return (
    <div className="billing-stack">
      <div className="billing-picker">
        <Select label="公司" placeholder="请选择公司" value={orgId} options={options} onChange={event => { if (confirmLeave('换公司')) setOrgId(event.target.value) }} />
      </div>
      {tenant ? <CompanyObjects key={tenant.tenant_id} orgId={tenant.tenant_id} name={companyName(tenant)} categories={state.categories} />
        : <EmptyState title="先选一家公司" description="选好后逐个核定塘和地块的计费类别和面积；核定过的才能开通 AI 会员。" />}
    </div>
  )
}
