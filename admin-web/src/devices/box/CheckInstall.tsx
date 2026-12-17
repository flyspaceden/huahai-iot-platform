// 核对安装记录：登记、更正、撤销、复核，和来源对不上的读数。每次只开一张表单，做完留在抽屉里接着核对。
import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { FarmClient } from '../../api/farm'
import { collectionInstant, collectionWall } from '../../collectionTime'
import { useUnsavedGuard } from '../../companySelection'
import { Button, Drawer, ErrorState, Loading, NumberField, Pill, Select, Textarea, TextField } from '../../design'
import { plainError } from '../../pondBoard/api'
import { probeReferenceName } from '../../probeReference'
import { notFound, reasonOf, useCommand } from '../../useCommand'
import { canDo, type BoxDetail, type DeviceAccess, type DeviceAction, type Expected, type ProbeDetail } from '../devices.api'
import { unitText } from '../../insurerScreen/model'
import { checkApi, type Candidate, type Change, type CheckAction, type Options, type PendingReading } from './checkInstall.api'
import { busCount, busLabel, when } from './Line'

const KINDS: Record<string, string> = { DEPLOY: '换地方', RETIRE: '拆回或报废', REGISTER: '登记探头', TRANSFER: '探头换盒子', REMOVE: '取下探头', CONTROL_PAUSE: '暂停控制', CONTROL_RECONFIRM: '重新确认控制' }
const REVIEWS: Record<string, string> = { PENDING: '待复核', VERIFIED: '复核无误', NEEDS_CORRECTION: '需要更正' }
const ACTIONS: Array<[Exclude<CheckAction, 'REGISTER'>, string, DeviceAction]> = [['CORRECT', '更正', 'CORRECT'], ['VOID', '撤销', 'VOID'], ['REVIEW', '复核', 'REVIEW_CHANGE']]
const DONE: Record<CheckAction, string> = { REGISTER: '探头已登记', CORRECT: '记录已更正', VOID: '记录已撤销', REVIEW: '复核已存下' }
const TITLES: Record<CheckAction, string> = { REGISTER: '登记探头', CORRECT: '更正', VOID: '撤销', REVIEW: '复核' }
const kindText = (change: Change) => KINDS[change.change_kind] ?? '安装记录'

type Props = { client: FarmClient; org: string; detail: BoxDetail; access: DeviceAccess; onClose: () => void; /** 存过东西：盒子页重读。 */ onChanged: () => void }
type Work = { action: 'REGISTER'; change?: undefined } | { action: Exclude<CheckAction, 'REGISTER'>; change: Change }

export default function CheckInstall({ client, org, detail, access, onClose, onChanged }: Props) {
  const [work, setWork] = useState<Work | null>(null), [locked, setLocked] = useState(false), [notice, setNotice] = useState('')
  const doubtful = detail.probes.filter(probe => probe.needs_review)
  const open = (next: Work) => { setNotice(''); setWork(next) }
  return <Drawer open title={work ? TITLES[work.action] : '核对安装记录'} description={detail.box.name} onClose={onClose} closeDisabled={locked} closeOnScrim={false}>
    {work ? <ChangeForm key={work.action + (work.change?.change_id ?? '')} client={client} org={org} detail={detail} action={work.action} change={work.change} onLocked={setLocked}
      onCancel={() => setWork(null)} onDone={() => { setNotice(DONE[work.action]); setWork(null); onChanged() }} /> : <div className="box-check">
      {notice && <p role="status" className="box-notice">{notice}</p>}
      {canDo(access, org, 'REGISTER') && <Unregistered client={client} org={org} detail={detail} onRegister={() => open({ action: 'REGISTER' })} />}
      <Changes client={client} org={org} detail={detail} doubtful={doubtful} allowed={(change, action, need) => change.allowed_actions.includes(action) && canDo(access, org, need)} onOpen={(action, change) => open({ action, change })} />
      {access.farm.has('iot.telemetry.read') && doubtful.map(probe => <PendingReadings key={probe.device_id} client={client} org={org} probe={probe} />)}
    </div>}
  </Drawer>
}

/** 换过来的探头后端认不出，也答“没登记”：已经在这台盒子上的要去掉。 */
const registrable = (options: Options, detail: BoxDetail) => options.source.registration_candidates.filter(item =>
  item.registration_state !== 'ASSIGNED' && !detail.probes.some(probe => probe.asset_id === item.technical_asset_id))

/** 盒子设置里有、还没登记成实物的探头。都登记了就什么也不显示。 */
function Unregistered({ client, org, detail, onRegister }: Pick<Props, 'client' | 'org' | 'detail'> & { onRegister: () => void }) {
  const [state, setState] = useState<Options | 'failed' | null>(null), [attempt, setAttempt] = useState(0)
  const gatewayId = detail.box.gateway_id
  useEffect(() => {
    let live = true
    checkApi.options(client, org, 'REGISTER', gatewayId).then(options => { if (live) setState(options) }).catch(() => { if (live) setState('failed') })
    return () => { live = false }
  }, [client, org, gatewayId, attempt])
  if (state === 'failed') return <p role="alert" className="box-error">有没有没登记的探头没有读出来。<Button size="sm" onClick={() => setAttempt(value => value + 1)}>重新读取</Button></p>
  const free = state ? registrable(state, detail) : []
  if (!free.length) return null
  return <section aria-label="没登记的探头">
    <header><h3>没登记的探头</h3><Button size="sm" onClick={onRegister}>登记</Button></header>
    <ul className="box-changes">{free.map(item => <li key={item.technical_asset_id}>{candidateText(item, busCount(detail))}</li>)}</ul>
  </section>
}
const candidateText = (item: Candidate, count: number) => [item.name, busLabel(item.bus_id, count), `地址 ${item.modbus_address}`].filter(Boolean).join('，')

function Changes({ client, org, detail, doubtful, allowed, onOpen }: Pick<Props, 'client' | 'org' | 'detail'> & {
  doubtful: ProbeDetail[]
  allowed: (change: Change, action: CheckAction, need: DeviceAction) => boolean
  onOpen: (action: Exclude<CheckAction, 'REGISTER'>, change: Change) => void
}) {
  const [rows, setRows] = useState<Change[] | null>(null), [conflicts, setConflicts] = useState<string[]>([]), [hidden, setHidden] = useState(false)
  const [cursor, setCursor] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const gatewayId = detail.box.gateway_id, probes = doubtful.map(probe => probe.device_id).join()
  const ticket = useRef(0)
  // 接口按公司列，这里只留和这台盒子有关的；换盒子的记录两台盒子都算
  const load = useCallback(async (from = '') => {
    const mine = ++ticket.current
    setBusy(true); setError('')
    let unseen = false
    try {
      const [page, ids] = await Promise.all([checkApi.changes(client, org, from), from ? Promise.resolve<string[]>([]) : Promise.all(probes.split(',').filter(Boolean).map(probe => checkApi.conflicts(client, org, probe).catch((reason): string[] => {
        // 只管一个基地的人看不到别的基地来的探头：少标几条，记录照样列
        if (!notFound(reason)) throw reason
        unseen = true
        return []
      }))).then(all => [...new Set(all.flat())])])
      // 对不上的那几条可能很早，直接按编号读
      const found = await Promise.all(ids.filter(id => !page.items.some(item => item.change_id === id)).map(id => checkApi.change(client, org, id).catch(reason => {
        // 牵涉看不到的塘：只少这一条
        if (notFound(reason)) return null
        throw reason
      })))
      const extra = found.filter(item => item !== null)
      if (mine !== ticket.current) return
      const fresh = [...extra, ...page.items.filter(item => ids.includes(item.change_id) || item.expected.some(value => value.kind === 'GATEWAY' && value.id === gatewayId))]
      setRows(old => [...from && old || [], ...fresh.filter(item => !from || !old?.some(value => value.change_id === item.change_id))])
      if (!from) { setConflicts(ids); setHidden(unseen || extra.length < found.length) }
      setCursor(page.has_more ? page.next_cursor ?? '' : '')
    } catch (reason) { if (mine !== ticket.current) return; if (from && reasonOf(reason) === 'CURSOR_INVALID') void load(); else setError(plainError(reason, '安装记录没有读出来。')) } finally { if (mine === ticket.current) setBusy(false) }
  }, [client, org, gatewayId, probes])
  useEffect(() => { void load(); return () => { ticket.current += 1 } }, [load])
  if (!rows) return error ? <ErrorState message={error} onRetry={() => { void load() }} /> : <Loading />
  const doubt = (change: Change) => conflicts.includes(change.change_id)
  const sorted = [...rows].sort((a, b) => Number(doubt(b)) - Number(doubt(a)))
  return <section aria-label="安装记录">
    <header><h3>安装记录</h3></header>
    {hidden && <p className="box-error">有对不上的记录你看不到，请联系公司负责人。</p>}
    {sorted.length > 0 && <ul className="box-changes">{sorted.map(change => {
      const voided = change.operation === 'VOID', review = REVIEWS[change.review_status]
      return <li key={change.change_id}>
        <div><strong>{kindText(change)}</strong>{doubt(change) ? <Pill tone="warn">对不上</Pill> : voided ? <Pill>已撤销</Pill> : review && <Pill tone={change.review_status === 'VERIFIED' ? 'ok' : 'warn'}>{review}</Pill>}</div>
        <span className="devices-muted ds-num">{when(change.occurred_at)}</span>
        {change.reason && <p>{change.reason}</p>}
        <div className="box-changes__actions">{ACTIONS.filter(([action, , need]) => allowed(change, action, need)).map(([action, label]) => <Button key={action} size="sm" aria-label={`${label}${kindText(change)} ${when(change.occurred_at)}`} onClick={() => onOpen(action, change)}>{label}</Button>)}</div>
      </li>
    })}</ul>}
    {!sorted.length && !cursor && !hidden && <p className="box-empty">还没有安装记录</p>}
    {error && <p role="alert" className="box-error">{error}</p>}
    {cursor && <Button variant="text" loading={busy} onClick={() => { void load(cursor) }}>看更早的</Button>}
  </section>
}

/** 最近 31 天里来源对不上、没有算进任何一口塘的读数。 */
function PendingReadings({ client, org, probe }: Pick<Props, 'client' | 'org'> & { probe: ProbeDetail }) {
  const [rows, setRows] = useState<PendingReading[] | null>(null), [cursor, setCursor] = useState(''), [busy, setBusy] = useState(false), [error, setError] = useState('')
  const [range] = useState(() => { const now = Date.now(); return { time_from: new Date(now - 31 * 86400_000).toISOString(), time_to: new Date(now).toISOString() } })
  const ticket = useRef(0)
  const load = useCallback(async (from = '') => {
    const mine = ++ticket.current
    setBusy(true); setError('')
    try {
      const page = await checkApi.pending(client, org, probe.device_id, range, from)
      if (mine !== ticket.current) return
      setRows(old => [...from && old || [], ...page.items]); setCursor(page.has_more ? page.next_cursor ?? '' : '')
    } catch (reason) { if (mine !== ticket.current) return; if (from && reasonOf(reason) === 'CURSOR_INVALID') void load(); else setError(plainError(reason, '待核对的读数没有读出来。')) } finally { if (mine === ticket.current) setBusy(false) }
  }, [client, org, probe.device_id, range])
  useEffect(() => { void load(); return () => { ticket.current += 1 } }, [load])
  const name = (row: PendingReading) => probeReferenceName(row.metric_code, row.source_type) ?? row.metric_name ?? probe.channels.find(channel => channel.metric_code === row.metric_code)?.label ?? `指标 ${row.metric_code}`
  return <section aria-label={`${probe.name}待核对的读数`}>
    <header><h3>{probe.name}待核对的读数</h3></header>
    {rows ? rows.length ? <ul className="box-log">{rows.map(row => <li key={`${row.event_id}:${row.gateway_id}:${row.channel_id}`}><time className="ds-num devices-muted" dateTime={row.observed_at}>{when(row.observed_at)}</time><span>{name(row)}</span><b className="ds-num">{row.value_text === null ? '—' : `${row.value_text} ${unitText(row.unit)}`.trim()}</b></li>)}</ul> : <p className="box-empty">最近 31 天没有</p> : !error && <Loading />}
    {error && <p role="alert" className="box-error">{error}<Button size="sm" onClick={() => { void load(rows ? cursor : '') }}>重新读取</Button></p>}
    {cursor && !error && <Button variant="text" loading={busy} onClick={() => { void load(cursor) }}>看更多</Button>}
  </section>
}

function merged(expected: Expected[], extra: Expected[]): Expected[] {
  return [...expected, ...extra.filter(item => !expected.some(old => old.kind === item.kind && old.id === item.id))]
}

function ChangeForm({ client, org, detail, action, change: opened, onLocked, onCancel, onDone }: Pick<Props, 'client' | 'org' | 'detail'> & {
  action: CheckAction; change?: Change; onLocked: (locked: boolean) => void; onCancel: () => void; onDone: () => void
}) {
  const [change, setChange] = useState(opened)
  const timed = action === 'REGISTER' || action === 'CORRECT', kind = action === 'REGISTER' ? 'REGISTER' : change!.change_kind
  const gatewayId = detail.box.gateway_id
  // 打开时就定好时间：结果不明再发一次时内容不能变
  const [occurredAt, setOccurredAt] = useState(() => opened?.occurred_at ?? new Date().toISOString())
  const [options, setOptions] = useState<Options | null>(null), [loading, setLoading] = useState(timed), [unread, setUnread] = useState('')
  const [reason, setReason] = useState(''), [invalid, setInvalid] = useState('')
  const [candidate, setCandidate] = useState(''), [unit, setUnit] = useState(''), [decision, setDecision] = useState('VERIFIED')
  const [target, setTarget] = useState({ gateway: '', bus: '', address: '' })
  const ticket = useRef(0), filled = useRef(false), box = useRef(detail)
  box.current = detail

  const loadOptions = useCallback(async () => {
    if (!timed) return
    const mine = ++ticket.current
    setLoading(true); setUnread('')
    try {
      const value = await checkApi.options(client, org, action, opened?.source_id ?? gatewayId, { occurred_at: occurredAt, change_id: opened?.change_id })
      if (mine !== ticket.current) return
      setOptions(value)
      // 只在第一次填上原来登记的，重读时不盖掉正在改的
      if (!filled.current) {
        filled.current = true
        const free = registrable(value, box.current)
        if (free.length === 1) setCandidate(free[0].technical_asset_id)
        if (value.change) { setUnit(value.change.target_unit_id ?? ''); setTarget({ gateway: value.change.target_gateway_id ?? '', bus: value.change.target_bus_id ?? '', address: String(value.change.target_modbus_address ?? '') }) }
      }
    } catch (problem) { if (mine === ticket.current) { setOptions(null); setUnread(plainError(problem, '可以选的没有读出来。')) } } finally { if (mine === ticket.current) setLoading(false) }
  }, [client, org, action, timed, gatewayId, opened, occurredAt])
  useEffect(() => { void loadOptions(); return () => { ticket.current += 1 } }, [loadOptions])

  const { run, busy, uncertain, error } = useCommand<object>()
  const locked = busy || uncertain
  useUnsavedGuard(locked || !!reason)
  useEffect(() => { onLocked(locked); return () => onLocked(false) }, [locked, onLocked])

  const zone = options?.source.business_timezone || change?.business_timezone || 'Asia/Shanghai'
  const gateways = options?.gateways.filter(item => item.station_id === detail.station.station_id || item.gateway_id === options.change?.target_gateway_id) ?? []
  const picked = gateways.find(item => item.gateway_id === target.gateway)
  const bus = picked?.buses.length === 1 ? picked.buses[0].bus_id : target.bus

  const build = (): { path: string; body: object } => {
    const text = reason.trim()
    if (timed) {
      if (!options) throw new Error('可以选的还没有读出来。')
      if (Date.parse(occurredAt) > Date.now() + 60_000) throw new Error('时间不能晚于现在。')
    }
    if (!text) throw new Error('请填写原因。')
    const base = { reason: text, expected: timed ? options!.expected : change!.expected, ...(timed ? { occurred_at: occurredAt } : {}) }
    if (action === 'REGISTER') {
      const probe = registrable(options!, detail).find(item => item.technical_asset_id === candidate)
      if (!probe) throw new Error('请选择探头。')
      return { path: '/sensor-assets/registrations', body: { ...base, gateway_id: gatewayId, config_revision: options!.source.config_revision, technical_asset_id: candidate,
        ...(probe.registration_state === 'RESTORABLE' ? { expected: merged(base.expected, probe.expected), physical_asset_id: probe.physical_asset_id } : {}) } }
    }
    const path = `/changes/${encodeURIComponent(change!.change_id)}/`
    if (action === 'VOID') return { path: path + 'voids', body: base }
    if (action === 'REVIEW') return { path: path + 'reviews', body: { ...base, decision } }
    if (kind === 'DEPLOY') {
      if (!unit) throw new Error('请选择装在哪。')
      return { path: path + 'corrections', body: { ...base, target_unit_id: unit } }
    }
    if (kind !== 'TRANSFER') return { path: path + 'corrections', body: base }
    const before = options!.change, address = Number(target.address)
    if (!picked) throw new Error('请选择换到哪台盒子。')
    if (!picked.buses.some(item => item.bus_id === bus)) throw new Error('请选择接在第几路。')
    if (!/^\d+$/.test(target.address) || address < 1 || address > 247) throw new Error('地址是 1 到 247 的整数。')
    // 去向没改：只更正时间，不带盒子的设置版本
    if (target.gateway === before?.target_gateway_id && bus === before.target_bus_id && address === before.target_modbus_address) return { path: path + 'corrections', body: base }
    // 那个位置上已经有一只：是同一只（或还没登记）才能接上
    const there = picked.registration_candidates.find(item => item.bus_id === bus && item.modbus_address === address)
    if (there && there.physical_asset_id !== null && there.physical_asset_id !== change!.source_id) throw new Error('那台盒子的这个地址已经有别的探头。')
    return { path: path + 'corrections', body: { ...base, target_gateway_id: picked.gateway_id, target_bus_id: bus, target_modbus_address: address,
      source_config_revision: options!.source.config_revision, target_config_revision: picked.config_revision,
      expected: merged(base.expected, [{ kind: 'GATEWAY', id: picked.gateway_id, version: picked.version }, ...there?.expected ?? []]), ...(there ? { target_technical_asset_id: there.technical_asset_id } : {}) } }
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    let request = { path: '', body: {} }
    setInvalid('')
    if (!uncertain) try { request = build() } catch (problem) { return setInvalid((problem as Error).message) }
    // 别人先改了：换成最新的版本，核对后再点一次
    const saved = await run(key => checkApi.send(client, org, request.path, request.body, key), async () => {
      if (timed) await loadOptions()
      else setChange(await checkApi.change(client, org, change!.change_id))
      return undefined
    })
    if (saved) onDone()
  }
  const setTime = (value: string) => { try { setOccurredAt(collectionInstant(value, zone, occurredAt)); setInvalid('') } catch (problem) { setInvalid((problem as Error).message) } }
  const units = options?.units.filter(item => item.station_id === detail.station.station_id) ?? []
  return <form className="box-form" noValidate onSubmit={event => { void submit(event) }}>
    {change && <p><strong>{kindText(change)}</strong> <span className="devices-muted ds-num">{when(change.occurred_at)}</span></p>}
    {action === 'REGISTER' && options && <Select label="探头" disabled={locked || loading} placeholder="请选择" value={candidate} options={registrable(options, detail).map(item => ({ value: item.technical_asset_id, label: candidateText(item, busCount(detail)) }))} onChange={event => setCandidate(event.target.value)} />}
    {action === 'CORRECT' && options && kind === 'DEPLOY' && <Select label="装在" disabled={locked || loading} placeholder="请选择" value={unit} options={units.map(item => ({ value: item.unit_id, label: item.name }))} onChange={event => setUnit(event.target.value)} />}
    {action === 'CORRECT' && options && kind === 'TRANSFER' && <>
      <Select label="换到" disabled={locked || loading} placeholder="请选择" value={target.gateway} options={gateways.map(item => ({ value: item.gateway_id, label: item.name }))} onChange={event => setTarget({ ...target, gateway: event.target.value, bus: '' })} />
      {picked && picked.buses.length > 1 && <Select label="接在" disabled={locked || loading} placeholder="请选择" value={bus} options={picked.buses.map(item => ({ value: item.bus_id, label: busLabel(item.bus_id, picked.buses.length) }))} onChange={event => setTarget({ ...target, bus: event.target.value })} />}
      <NumberField label="地址" inputMode="numeric" maxLength={3} disabled={locked || loading} value={target.address} onChange={event => setTarget({ ...target, address: event.target.value.trim() })} />
    </>}
    {timed && <TextField type="datetime-local" label="实际时间" disabled={locked} value={collectionWall(occurredAt, zone)} onChange={event => setTime(event.target.value)} />}
    {action === 'REVIEW' && <Select label="结论" disabled={locked} value={decision} options={[{ value: 'VERIFIED', label: '复核无误' }, { value: 'NEEDS_CORRECTION', label: '需要更正' }]} onChange={event => setDecision(event.target.value)} />}
    <Textarea label="原因" maxLength={2000} disabled={locked} value={reason} onChange={event => setReason(event.target.value)} />
    {unread && <p role="alert" className="box-error">{unread}<Button size="sm" onClick={() => { void loadOptions() }}>重新读取</Button></p>}
    {(invalid || error) && <p role="alert" className="box-error">{invalid || error}</p>}
    <div className="box-form__foot"><Button disabled={locked} onClick={onCancel}>取消</Button><Button variant={action === 'VOID' ? 'danger' : 'primary'} type="submit" loading={busy} disabled={!uncertain && timed && (loading || !options)}>{action === 'VOID' ? '撤销' : '保存'}</Button></div>
  </form>
}
