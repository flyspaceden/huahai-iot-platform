import { useEffect, useRef, useState, type FormEvent } from 'react'
import { farmError, type FarmClient } from './api/farm'
import type { FarmPage } from './farmTypes'
import './farm-unit-registry.css'
import './farm-field-registry.css'
import { Button, NumberField, Select, TextField } from './design'
import { FieldCameras } from './fieldCameras/FieldCameras'

/** 地块：生产单元里 unit_type=FIELD 的那一类；作物和土壤放在单独的地块档案里。 */
type Field = { unit_id: string; station_id: string; group_id: string; unit_type: string; name: string; area_value: string | null; area_unit: string | null; status: string; version: number }
export type FieldProfile = { unit_id: string; crop_code: string | null; crop_name: string | null; crop_status?: string | null; soil_texture: string | null; field_capacity_pct: string | number | null; version: number }
/** GET ORG/crops：平台作物清单里在用的作物（按平台排好的顺序）。 */
type CropOption = { code: string; name: string }
type Parents = { stations: { station_id: string; name: string }[]; groups: { group_id: string; station_id: string; name: string }[] }
type Draft = { name: string; group_id: string; area_value: string; area_unit: string; crop_code: string; soil_texture: string; field_capacity_pct: string }

export const SOILS = [{ value: '', label: '不填' }, { value: 'SAND', label: '砂土' }, { value: 'LOAM', label: '壤土' }, { value: 'CLAY', label: '黏土' }]
const AREA_UNITS = ['亩', '平方米', '公顷']
const READ_PERMISSIONS = ['structure.unit.read', 'structure.unit.create', 'structure.unit.update']
const blank = (): Draft => ({ name: '', group_id: '', area_value: '', area_unit: '', crop_code: '', soil_texture: '', field_capacity_pct: '' })
const capacityText = (value: FieldProfile['field_capacity_pct']) => value == null ? '' : String(value)
const draftFrom = (field: Field, profile: FieldProfile | undefined): Draft => ({ name: field.name, group_id: field.group_id, area_value: field.area_value || '', area_unit: field.area_unit || '', crop_code: profile?.crop_code || '', soil_texture: profile?.soil_texture || '', field_capacity_pct: capacityText(profile?.field_capacity_pct ?? null) })
const reasonCode = (error: unknown) => error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
const validProfile = (value: FieldProfile, unit: string) => !!value && value.unit_id === unit && Number.isSafeInteger(value.version)
const validParents = (value: Parents) => Array.isArray(value?.stations) && Array.isArray(value?.groups)
const validCrops = (value: { items?: unknown }) => Array.isArray(value?.items) && value.items.every(row => row && typeof row === 'object' && typeof (row as CropOption).code === 'string' && typeof (row as CropOption).name === 'string')
const disabledMark = (profile: FieldProfile) => profile.crop_status === 'DISABLED' ? '（已停用）' : ''
/** 列表里的作物：读档案失败写“未读取”，没填过写“未填写”。 */
export const cropLabel = (profile: FieldProfile | undefined, failed = false) => failed ? '未读取' : profile?.crop_code ? (profile.crop_name || profile.crop_code) + disabledMark(profile) : '未填写'

/** 后台“高级：分组与采样位置”里的地块：新建地块、选作物、填土壤质地和田间持水量。 */
export default function FarmFieldRegistry({ client, company, permissions, onSaved }: { client: FarmClient; company: string; permissions: string[]; onSaved?: () => void }) {
  const [rows, setRows] = useState<Field[]>([]), [profiles, setProfiles] = useState<Record<string, FieldProfile>>({}), [unread, setUnread] = useState<Record<string, true>>({}), [crops, setCrops] = useState<CropOption[] | null>(null), [cropError, setCropError] = useState(''), [parents, setParents] = useState<Parents>({ stations: [], groups: [] })
  const [cursor, setCursor] = useState<string | null>(null), [selected, setSelected] = useState<Field | null>(null), [creating, setCreating] = useState(false), [draft, setDraft] = useState<Draft>(blank)
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false), [error, setError] = useState(''), [notice, setNotice] = useState('')
  const epoch = useRef(0), activeCompany = useRef(company)
  activeCompany.current = company
  const canRead = permissions.includes('structure.unit.read'), canCreate = permissions.includes('structure.unit.create'), canEdit = permissions.includes('structure.unit.update')
  const path = (value: string) => client.organizationPath(company, value)
  const active = (ticket: number) => epoch.current === ticket && activeCompany.current === company
  const readProfiles = async (fields: Field[], ticket: number) => {
    if (!canRead || !fields.length) return
    const found = await Promise.all(fields.map(field => client.request<FieldProfile>(path(`/units/${encodeURIComponent(field.unit_id)}/field-profile`)).then(value => validProfile(value, field.unit_id) ? value : null).catch(() => null)))
    if (!active(ticket)) return
    setProfiles(previous => ({ ...previous, ...Object.fromEntries(found.filter((row): row is FieldProfile => !!row).map(row => [row.unit_id, row])) }))
    setUnread(previous => { const next = { ...previous }; fields.forEach((field, index) => { if (found[index]) delete next[field.unit_id]; else next[field.unit_id] = true }); return next })
  }
  useEffect(() => {
    const ticket = ++epoch.current
    setRows([]); setProfiles({}); setUnread({}); setCrops(null); setCropError(''); setSelected(null); setCreating(false); setDraft(blank()); setError(''); setNotice(''); setBusy(false)
    if (!permissions.some(code => READ_PERMISSIONS.includes(code))) return
    setLoading(true)
    // 作物下拉读平台清单（只列在用的）；读不到时不让保存，免得存进清单里没有的作物。
    client.request<{ items: CropOption[] }>(path('/crops')).then(value => {
      if (!active(ticket)) return
      if (!validCrops(value)) throw new Error('作物清单没有读全')
      setCrops(value.items)
    }).catch(() => { if (active(ticket)) setCropError('作物清单没有读取成功，请刷新页面后再选作物。') })
    void Promise.all([
      client.request<Parents>(path('/pond-maps/options')),
      canRead ? client.request<FarmPage<Field>>(path('/units?limit=50')) : Promise.resolve({ items: [], has_more: false, next_cursor: null }),
    ]).then(async ([nextParents, page]) => {
      if (!active(ticket)) return
      if (!validParents(nextParents) || !Array.isArray(page.items)) throw new Error('地块目录没有读全，请刷新页面。')
      const fields = page.items.filter(row => row.unit_type === 'FIELD')
      setParents(nextParents); setRows(fields); setCursor(page.has_more ? page.next_cursor : null)
      await readProfiles(fields, ticket)
    }).catch(failure => { if (active(ticket)) setError(farmError(failure)) }).finally(() => { if (active(ticket)) setLoading(false) })
    return () => { epoch.current++ }
    // 换公司或换账号时丢掉旧列表。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [client, company, permissions])
  async function more() {
    if (!cursor || loading || busy) return
    const ticket = epoch.current; setLoading(true)
    try {
      const page = await client.request<FarmPage<Field>>(path('/units?limit=50&cursor=' + encodeURIComponent(cursor)))
      if (!active(ticket)) return
      const fields = page.items.filter(row => row.unit_type === 'FIELD' && !rows.some(old => old.unit_id === row.unit_id))
      setRows(previous => [...previous, ...fields]); setCursor(page.has_more ? page.next_cursor : null)
      await readProfiles(fields, ticket)
    } catch (failure) { if (active(ticket)) setError(farmError(failure)) } finally { if (active(ticket)) setLoading(false) }
  }
  async function open(field: Field) {
    if (busy) return
    const ticket = epoch.current; setLoading(true); setError(''); setNotice('')
    try {
      const profile = await client.request<FieldProfile>(path(`/units/${encodeURIComponent(field.unit_id)}/field-profile`))
      if (!active(ticket)) return
      if (!validProfile(profile, field.unit_id)) throw new Error('地块档案没有读全，请重试。')
      setProfiles(previous => ({ ...previous, [field.unit_id]: profile })); setUnread(previous => { const next = { ...previous }; delete next[field.unit_id]; return next })
      setSelected(field); setCreating(false); setDraft(draftFrom(field, profile))
    } catch (failure) { if (active(ticket)) setError(farmError(failure)) } finally { if (active(ticket)) setLoading(false) }
  }
  /** 作物、土壤、持水量的检查；返回要提交的地块档案内容，不合格时返回提示。 */
  function profileBody(): Record<string, unknown> | string {
    if (!crops) return cropError || '作物清单还在读取，请稍候。'
    if (!draft.crop_code) return '请选择作物。'
    const capacity = draft.field_capacity_pct.trim()
    if (capacity && (!/^\d{1,3}(?:\.\d{1,2})?$/.test(capacity) || Number(capacity) <= 0 || Number(capacity) > 100)) return '田间持水量要大于 0、不超过 100，最多两位小数。'
    return { crop_code: draft.crop_code, soil_texture: draft.soil_texture || null, field_capacity_pct: capacity || null }
  }
  async function create(event: FormEvent) {
    event.preventDefault(); if (busy || !canCreate) return
    const name = draft.name.trim()
    if (!name) { setError('请填写地块名称。'); return }
    if (!draft.group_id) { setError('请选择管理组。'); return }
    if (draft.area_value || draft.area_unit) {
      if (!/^(?:0|[1-9]\d{0,11})(?:\.\d{1,3})?$/.test(draft.area_value) || !/[1-9]/.test(draft.area_value)) { setError('面积要大于 0，最多 12 位整数、3 位小数。'); return }
      if (!draft.area_unit) { setError('请选择面积单位。'); return }
    }
    const profile = profileBody(); if (typeof profile === 'string') { setError(profile); return }
    const ticket = epoch.current; setBusy(true); setError(''); setNotice('')
    let field: Field
    try {
      field = await client.request<Field>(path('/units'), 'POST', { client_command_id: crypto.randomUUID(), group_id: draft.group_id, unit_type: 'FIELD', name, ...(draft.area_value ? { area_value: draft.area_value, area_unit: draft.area_unit } : {}) })
      if (!active(ticket)) return
      if (!field?.unit_id || field.unit_type !== 'FIELD') throw new Error('地块是否建好还没确认，请刷新列表核对后再试。')
    } catch (failure) { if (active(ticket)) { setError(farmError(failure)); setBusy(false) } return }
    setRows(previous => [field, ...previous.filter(row => row.unit_id !== field.unit_id)])
    try {
      const saved = await client.request<FieldProfile>(path(`/units/${encodeURIComponent(field.unit_id)}/field-profile`), 'PUT', { client_command_id: crypto.randomUUID(), expected_version: 0, ...profile })
      if (!active(ticket)) return
      if (!validProfile(saved, field.unit_id)) throw new Error('作物是否保存还没确认')
      setProfiles(previous => ({ ...previous, [field.unit_id]: saved }))
      setCreating(false); setDraft(blank()); setNotice('地块已建好。')
    } catch {
      if (!active(ticket)) return
      setCreating(false); setDraft(blank()); setError('地块已建好，作物还没保存，请在列表里点这个地块再保存一次。')
    } finally { if (active(ticket)) setBusy(false) }
    onSaved?.()
  }
  async function saveProfile(event: FormEvent) {
    event.preventDefault(); if (busy || !selected || !canEdit) return
    const name = draft.name.trim()
    if (!name) { setError('请填写地块名称。'); return }
    const profile = profileBody(); if (typeof profile === 'string') { setError(profile); return }
    const ticket = epoch.current, field = selected; setBusy(true); setError(''); setNotice('')
    try {
      let current = field
      if (name !== field.name) {
        current = await client.request<Field>(path(`/units/${encodeURIComponent(field.unit_id)}`), 'PATCH', { client_command_id: crypto.randomUUID(), expected_version: field.version, name })
        if (!active(ticket)) return
        if (current?.unit_id !== field.unit_id) throw new Error('名称是否保存还没确认，请重新打开这个地块核对。')
        setRows(previous => previous.map(row => row.unit_id === current.unit_id ? current : row)); setSelected(current)
      }
      const saved = await client.request<FieldProfile>(path(`/units/${encodeURIComponent(field.unit_id)}/field-profile`), 'PUT', { client_command_id: crypto.randomUUID(), expected_version: profiles[field.unit_id]?.version ?? 0, ...profile })
      if (!active(ticket)) return
      if (!validProfile(saved, field.unit_id)) throw new Error('作物是否保存还没确认，请重新打开这个地块核对。')
      setProfiles(previous => ({ ...previous, [field.unit_id]: saved })); setDraft(draftFrom(current, saved)); setNotice('地块档案已保存。')
      onSaved?.()
    } catch (failure) {
      if (active(ticket)) setError(reasonCode(failure) === 'VERSION_CONFLICT' ? '这个地块刚被别人改过，请重新打开再保存。' : farmError(failure))
    } finally { if (active(ticket)) setBusy(false) }
  }
  async function toggleStatus() {
    if (!selected || !canEdit || busy) return
    const ticket = epoch.current; setBusy(true); setError(''); setNotice('')
    try {
      const next = await client.request<Field>(path(`/units/${encodeURIComponent(selected.unit_id)}`), 'PATCH', { client_command_id: crypto.randomUUID(), expected_version: selected.version, status: selected.status === 'ACTIVE' ? 'INACTIVE' : 'ACTIVE' })
      if (!active(ticket)) return
      if (next?.unit_id !== selected.unit_id) throw new Error('状态是否保存还没确认，请重新打开这个地块核对。')
      setRows(previous => previous.map(row => row.unit_id === next.unit_id ? next : row)); setSelected(next)
      setNotice(next.status === 'INACTIVE' ? '地块已停用，历史记录保留。' : '地块已恢复使用。')
      onSaved?.()
    } catch (failure) { if (active(ticket)) setError(reasonCode(failure) === 'VERSION_CONFLICT' ? '这个地块刚被别人改过，请重新打开再操作。' : farmError(failure)) } finally { if (active(ticket)) setBusy(false) }
  }
  if (!permissions.some(code => READ_PERMISSIONS.includes(code))) return null
  const groupLabel = (group: Parents['groups'][number]) => [parents.stations.find(station => station.station_id === group.station_id)?.name, group.name].filter(Boolean).join(' / ')
  const set = (key: keyof Draft) => (event: { target: { value: string } }) => setDraft(previous => ({ ...previous, [key]: event.target.value }))
  const editing = creating || !!selected
  // 编辑已有地块：它当前的作物若已停用（或不在在用清单里），仍放进下拉，标“已停用”。
  const currentProfile = selected ? profiles[selected.unit_id] : undefined
  const cropOptions = (crops ?? []).map(row => ({ value: row.code, label: row.name }))
  if (!creating && currentProfile?.crop_code && !cropOptions.some(row => row.value === currentProfile.crop_code)) cropOptions.push({ value: currentProfile.crop_code, label: (currentProfile.crop_name || currentProfile.crop_code) + (currentProfile.crop_status === 'DISABLED' ? '（已停用）' : '') })
  const profileFields = <>
    <Select label="作物" value={draft.crop_code} placeholder={crops ? '请选择' : cropError ? '作物清单没读到' : '正在读取作物…'} options={cropOptions} onChange={set('crop_code')} error={cropError || undefined} />
    <Select label="土壤质地" value={draft.soil_texture} options={SOILS} onChange={set('soil_texture')} />
    <NumberField label="田间持水量" unit="%" value={draft.field_capacity_pct} onChange={set('field_capacity_pct')} hint="按体积含水率填，单位 %。填了土壤质地和这一项，报告才会按国家标准判定干旱。" />
  </>
  return <section className="farm-section unit-registry" aria-label="地块"><header><h2>地块</h2>{canCreate && <Button variant="primary" disabled={busy || loading} onClick={() => { setCreating(true); setSelected(null); setDraft(blank()); setError(''); setNotice('') }}>新建地块</Button>}</header>
    {error && <p className="form-error" role="alert">{error}</p>}{notice && <p className="farm-notice" role="status">{notice}</p>}{loading && <p role="status">正在读取地块…</p>}
    <div className="unit-registry-layout"><div>
      {rows.map(field => <button type="button" className={'unit-registry-row ' + (selected?.unit_id === field.unit_id ? 'selected' : '')} key={field.unit_id} disabled={!canRead || busy || loading} onClick={() => { void open(field) }}>
        <span><strong>{field.name}</strong><span style={{ display: 'block' }}>{cropLabel(profiles[field.unit_id], !!unread[field.unit_id])}</span></span>
        <span>{field.area_value ? `${field.area_value} ${field.area_unit || ''}` : '面积未填写'}</span><em>{field.status === 'ACTIVE' ? '在用' : '停用'}</em>
      </button>)}
      {!loading && !rows.length && <p>{cursor ? '这一页没有地块，可以继续读取。' : '还没有地块。'}</p>}
      {cursor && <Button disabled={loading || busy} onClick={() => { void more() }}>更多地块</Button>}
    </div>
      {editing && <form className="field-registry-editor" onSubmit={event => { void (creating ? create(event) : saveProfile(event)) }}>
        <h3>{creating ? '新建地块' : `${selected?.name} · ${selected?.status === 'ACTIVE' ? '在用' : '停用'}`}</h3>
        <fieldset disabled={busy || loading || (!creating && !canEdit)}>
          <TextField label="地块名称" value={draft.name} maxLength={200} onChange={set('name')} />
          {creating && <Select label="管理组" value={draft.group_id} placeholder="请选择" options={parents.groups.map(group => ({ value: group.group_id, label: groupLabel(group) }))} onChange={set('group_id')} />}
          {creating && !parents.groups.length && <p>还没有可选的管理组，请先在下方“管理组与采样位置”里新增。</p>}
          {creating ? <><NumberField label="面积" value={draft.area_value} onChange={set('area_value')} /><Select label="面积单位" value={draft.area_unit} placeholder="请选择" options={AREA_UNITS.map(unit => ({ value: unit, label: unit }))} onChange={set('area_unit')} /></>
            : <p>面积：{selected?.area_value ? `${selected.area_value} ${selected.area_unit || ''}` : '未填写'}</p>}
          {profileFields}
        </fieldset>
        <div className="farm-actions">
          {(creating ? canCreate : canEdit) && <Button variant="primary" type="submit" disabled={busy || loading}>保存</Button>}
          {selected && canEdit && <Button disabled={busy || loading} onClick={() => { void toggleStatus() }}>{selected.status === 'ACTIVE' ? '停用地块' : '恢复使用'}</Button>}
          <Button variant="text" size="sm" disabled={busy} onClick={() => { setCreating(false); setSelected(null); setDraft(blank()); setError('') }}>{creating ? '取消' : '收起'}</Button>
        </div>
      </form>}
    </div>{selected && canRead && <FieldCameras client={client} company={company} unitId={selected.unit_id} permissions={permissions} />}</section>
}
