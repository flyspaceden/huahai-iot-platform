import { lazy, Suspense, useCallback, useContext, useEffect, useId, useMemo, useRef, useState, type FormEvent } from 'react'
import { Button, Checkbox, Dialog, EmptyState, ErrorState, Loading, PageHeader, Pill, Segmented, Select, Tabs, TextField, Textarea, Toolbar, Truncate, tabPanelProps, type Tone } from '../design'
import { plainError } from '../pondBoard/api'
import '../board.css'
import '../pondBoard/pondBoard.css'
import { shortTime } from '../pondBoard/time'
import { useFarmCompany } from '../pondBoard/useFarmCompany'
import { boardStatus, canSyncConfig, deviceApi, deviceName, deviceTitle, resolutionLabels, syncPending, type DataStatus, type Device, type DeviceBoard, type Disposition, type Resolution, type WorkOrder } from './api'
import './deviceBoard.css'
import { adminPageAllowed } from '../AdminSidebar'
import { PermissionContext } from '../PermissionContext'
import type { AuthenticatedUser } from '../types'

import type { GuidePreset } from './AddProbeGuide'
import SensorMoveDialog from './SensorMoveDialog'
import { GUIDE_QUERY_KEYS } from './addProbeProgress'
import BoxMoveDialog from './BoxMoveDialog'
import BoxRetireDialog from './BoxRetireDialog'
import { buildCards, countStatus, filterCard, groupCards, inScope, NO_FILTERS, NO_STATION, readFilters, writeFilters, type DeviceFilters, type DeviceGroup, type KindFilter, type StatusFilter } from './deviceFilters'

// 加盒子向导、加探头引导只在点开时下载（含串口与接入逻辑）
const InstallWizard = lazy(() => import('./InstallWizard'))
const AddProbeGuide = lazy(() => import('./AddProbeGuide'))
const BoxWifiDialog = lazy(() => import('./BoxWifiDialog'))
type View = { kind: 'box' } | { kind: 'probe'; preset?: GuidePreset } | null

// 状态颜色只表达严重程度：离线/从未收到数据=红，延迟=橙，正常=绿，未安装=灰。
const statusTone: Record<DataStatus, Tone> = { NORMAL: 'ok', DELAYED: 'warn', OFFLINE: 'crit', NO_DATA: 'crit', NOT_INSTALLED: 'neutral' }
const toneOf = (d: Device): Tone => d.link_state === 'NOT_SET_UP' ? 'warn' : statusTone[boardStatus(d)]
type Tab = 'devices' | 'orders'

/** 盒子行“更多”：改 WiFi / 拆回（在塘里时）/ 报废，各按各的权限。点外面或按 Esc 收起。 */
function MoreMenu({ device, onWifi, onRetire }: { device: Device; onWifi?: () => void; onRetire?: (disposition: Disposition) => void }) {
  const [open, setOpen] = useState(false)
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const close = (event: MouseEvent | KeyboardEvent) => {
      if (event instanceof KeyboardEvent ? event.key === 'Escape' : !box.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close)
    document.addEventListener('keydown', close)
    return () => { document.removeEventListener('mousedown', close); document.removeEventListener('keydown', close) }
  }, [open])
  const menuId = `device-more-${device.device_id}`
  const pick = (disposition: Disposition) => { setOpen(false); onRetire?.(disposition) }
  return (
    <div className="device-more" ref={box}>
      <Button size="sm" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
        aria-label={`更多操作：${deviceTitle(device)}`} onClick={() => setOpen(v => !v)}>更多</Button>
      {open && (
        <div id={menuId} role="menu" className="device-more__menu" aria-label={`更多操作：${deviceTitle(device)}`}>
          {onWifi && <button type="button" role="menuitem" className="device-more__item" onClick={() => { setOpen(false); onWifi() }}>改 WiFi</button>}
          {onRetire && device.installed && <button type="button" role="menuitem" className="device-more__item" onClick={() => pick('DETACHED')}>拆回</button>}
          {onRetire && <button type="button" role="menuitem" className="device-more__item device-more__item--danger" onClick={() => pick('SCRAPPED')}>报废</button>}
        </div>
      )}
    </div>
  )
}
/** 顶部状态卡：可点，只看这个状态；再点一次取消。 */
const STATUS_CARDS: Array<{ key: Exclude<StatusFilter, ''>; label: string; tone: (n: number) => Tone | undefined }> = [
  { key: 'OFFLINE', label: '离线', tone: n => (n ? 'crit' : undefined) },
  { key: 'NO_DATA', label: '从未收到数据', tone: n => (n ? 'crit' : undefined) },
  { key: 'DELAYED', label: '数据延迟', tone: n => (n ? 'warn' : undefined) },
  { key: 'NORMAL', label: '正常', tone: () => 'ok' },
  { key: 'NOT_INSTALLED', label: '未安装', tone: () => undefined },
  { key: 'ORDERS', label: '待修', tone: n => (n ? 'warn' : undefined) },
]
const KIND_OPTIONS = [{ value: '', label: '全部' }, { value: 'GATEWAY', label: '盒子' }, { value: 'SENSOR', label: '探头' }]
const shortId = (id: string) => id.replace(/-/g, '').slice(0, 6)

type Action = { kind: 'report'; device: Device } | { kind: 'wifi'; device: Device } | { kind: 'move'; device: Device } | { kind: 'sensor-move'; device: Device } | { kind: 'retire'; device: Device; disposition: Disposition } | { kind: 'complete'; order: WorkOrder } | null

export default function DeviceBoardWorkspace({ local = false, user, onOpen }: { local?: boolean
  /** 登录账号：有它且有相应权限时显示“加盒子”“加探头”。 */
  user?: AuthenticatedUser
  /**
   * 后台里：“加盒子”“加探头”切到对应页面（侧栏高亮跟着走），盒子 / 塘 / 公司写进地址栏带过去；
   * 不传时（本地样张）在设备中心里原地打开。
   */
  onOpen?: (page: 'add-box' | 'add-probe') => void }) {
  const { client, companies, org, bootstrap, error, setError, choose, permissions } = useFarmCompany(local)
  const access = useContext(PermissionContext)
  // 加盒子、加探头是两件独立的事，各按自己的权限显示
  const canAddBox = Boolean(user) && adminPageAllowed('add-box', access)
  const canAddProbe = Boolean(user) && adminPageAllowed('add-probe', access)
  // 地址带 install=1（旧“新增网关接入”入口跳来）时直接打开加盒子
  const [view, setView] = useState<View>(() => (canAddBox && new URLSearchParams(window.location.search).get('install') === '1' ? { kind: 'box' } : null))
  // 回到设备中心（后退或“返回设备中心”）时去掉只给加盒子 / 加探头用的参数，保留公司
  useEffect(() => {
    const q = new URLSearchParams(window.location.search)
    const extra = ['station_id', 'unit_id', ...GUIDE_QUERY_KEYS].filter(key => key !== 'install' && q.has(key))
    if (!extra.length) return
    for (const key of extra) q.delete(key)
    window.history.replaceState(window.history.state, '', window.location.pathname + (q.size ? '?' + q : '') + window.location.hash)
  }, [])
  const [board, setBoard] = useState<DeviceBoard | null>(null)
  const [orders, setOrders] = useState<WorkOrder[] | null>(null)
  const [tab, setTab] = useState<Tab>('devices')
  const [problemsOnly, setProblemsOnly] = useState(false)
  const [showScrapped, setShowScrapped] = useState(false)
  // 基地 / 塘口 / 状态 / 类型 / 搜索：写进地址栏，刷新、返回不丢
  const [filters, setFilters] = useState<DeviceFilters>(() => readFilters(window.location.search))
  const [filtersOpen, setFiltersOpen] = useState(false)
  const filterId = useId()
  useEffect(() => { writeFilters(filters) }, [filters])
  const patchFilters = (patch: Partial<DeviceFilters>) => setFilters(prev => ({ ...prev, ...patch }))
  // 换公司时基地 / 塘口不再适用（第一次进来不清，地址栏带来的要用）
  const lastOrg = useRef('')
  useEffect(() => {
    if (!org) return
    if (lastOrg.current && lastOrg.current !== org) setFilters(prev => ({ ...prev, station: '', unit: '' }))
    lastOrg.current = org
  }, [org])
  const [action, setAction] = useState<Action>(null)
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [formError, setFormError] = useState('')
  const formId = 'device-action-form'
  const [form, setForm] = useState({ title: '', detail: '', resolution: 'FIXED' as Resolution, note: '' })

  const load = useCallback(async () => {
    if (!org) return
    try {
      const [b, o] = await Promise.all([deviceApi.board(client, org, showScrapped), deviceApi.orders(client, org)])
      setBoard(b)
      setOrders(o.items)
    } catch (reason) {
      setError(plainError(reason, '设备情况没有读取成功。'))
    }
  }, [client, org, setError, showScrapped])
  useEffect(() => { void load() }, [load])

  const canHandle = permissions.has('collection.deploy')
  // 同步换盒后的采集配置（导入配置计划）要所在公司的 sensor:update
  const canSync = canSyncConfig(access, org)
  const [syncing, setSyncing] = useState('')
  const [syncError, setSyncError] = useState('')
  async function sync(d: Device) {
    if (syncing) return
    setSyncing(d.device_id); setSyncError(''); setNotice('')
    try {
      await syncPending(client, org, d.pending_changes ?? [])
      setNotice(`已同步配置：${deviceName(d)}。盒子联网后自动生效。`)
      await load()
    } catch (reason) {
      setSyncError(`${deviceName(d)} 的配置没有同步成功：${plainError(reason)}`)
    } finally { setSyncing('') }
  }
  const units = (bootstrap?.units ?? []).filter(u => u.status !== 'INACTIVE')
  const cards = useMemo(() => buildCards(board?.items ?? []), [board])
  const scoped = cards.filter(card => inScope(card, filters))
  const counts = countStatus(scoped)
  const groups = groupCards(scoped.flatMap(card => filterCard(card, filters, problemsOnly) ?? []))
  const filtering = Boolean(filters.station || filters.status || filters.kind || filters.q.trim())
  // 手机宽度下筛选折叠成“筛选”按钮：按钮上带已选几项（状态卡本身看得见，不算）
  const folded = [filters.station, filters.kind, filters.q.trim()].filter(Boolean).length
  const clearFilters = () => { setFilters(NO_FILTERS); setProblemsOnly(false) }
  // 基地、塘口的名称：基地取公司资料，塘口取设备上带的名称
  const stationNames = new Map((bootstrap?.stations ?? []).map(s => [String(s.station_id), String(s.name ?? '')]))
  const stationName = (id: string | null) => (id ? stationNames.get(id) || `基地 #${shortId(id)}` : '未分配基地')
  const stationOrder = [...stationNames.keys()]
  const stationIds = [...new Set(cards.map(card => card.station ?? NO_STATION))]
    .sort((a, b) => (a === NO_STATION ? 1 : b === NO_STATION ? -1 : (stationOrder.indexOf(a) + 1 || 1e6) - (stationOrder.indexOf(b) + 1 || 1e6)))
  if (filters.station && !stationIds.includes(filters.station)) stationIds.push(filters.station)
  const stationOptions = stationIds.map(id => ({ value: id, label: id === NO_STATION ? '未分配基地' : stationName(id) }))
  const unitOrder = (bootstrap?.units ?? []).map(u => String(u.unit_id))
  const pondOptions = filters.station && filters.station !== NO_STATION
    ? [...new Map(cards.filter(card => card.station === filters.station && card.unit).map(card => [card.unit!, card.unitName ?? '未知塘'])).entries()]
      .sort(([a], [b]) => (unitOrder.indexOf(a) + 1 || 1e6) - (unitOrder.indexOf(b) + 1 || 1e6))
      .map(([value, label]) => ({ value, label }))
    : []
  if (filters.unit && !pondOptions.some(o => o.value === filters.unit)) pondOptions.push({ value: filters.unit, label: '已选塘口' })
  // 组标题：看多个基地时塘口前带基地名
  const manyStations = !filters.station && new Set(groups.map(g => g.station ?? NO_STATION)).size > 1
  const groupTitle = (g: DeviceGroup) => g.unit
    ? (manyStations ? `${stationName(g.station)} · ` : '') + (g.unitName ?? '未知塘')
    : !g.station ? '未分配基地' : manyStations ? `${stationName(g.station)} · 未安装` : '未安装'
  const names = new Map((board?.items ?? []).map(d => [d.device_id, deviceTitle(d)]))
  // 每台盒子上的探头数：没有探头的盒子在行上提示
  const probeCount = new Map<string, number>()
  for (const d of board?.items ?? []) if (d.kind === 'SENSOR' && d.installed) probeCount.set(d.gateway_id, (probeCount.get(d.gateway_id) ?? 0) + 1)
  const probePreset = (d: Device, mode: GuidePreset['mode']): GuidePreset | undefined =>
    d.station_id && d.unit_id && d.gateway_id ? { mode, stationId: d.station_id, unitId: d.unit_id, gatewayId: d.gateway_id, gatewayName: d.kind === 'GATEWAY' ? deviceName(d) : undefined,
      // 看原因的那只探头按“总线 + 地址”认：看板的探头编号是实物编号，和采集配置里的技术编号不同
      ...(mode === 'check' && d.kind === 'SENSOR' && d.address != null ? { sensorAddress: d.address, ...(d.bus_id ? { sensorBus: d.bus_id } : {}), sensorName: deviceName(d) } : {}) } : undefined
  /** 打开加盒子 / 加探头：后台里切页面（地址栏带上公司与盒子），本地样张原地打开。 */
  function openGuide(next: Exclude<View, null>) {
    if (!onOpen) { setView(next); return }
    const q = new URLSearchParams(window.location.search)
    if (org) q.set('company_id', org)
    for (const key of GUIDE_QUERY_KEYS) q.delete(key)
    const preset = next.kind === 'probe' ? next.preset : undefined
    if (preset) {
      q.set('station_id', preset.stationId); q.set('unit_id', preset.unitId); q.set('gateway_id', preset.gatewayId)
      if (preset.mode === 'check') q.set('check', '1')
      if (preset.mode === 'check' && preset.sensorAddress) { q.set('sensor_address', String(preset.sensorAddress)); if (preset.sensorBus) q.set('sensor_bus', preset.sensorBus) }
    }
    window.history.replaceState(null, '', window.location.pathname + '?' + q)
    onOpen(next.kind === 'box' ? 'add-box' : 'add-probe')
  }
  function closeView() {
    setView(null)
    const q = new URLSearchParams(window.location.search)
    for (const key of GUIDE_QUERY_KEYS) q.delete(key)
    window.history.replaceState(null, '', window.location.pathname + (q.size ? '?' + q : ''))
    void load()
  }

  function open(next: Action) {
    setFormError('')
    setForm({ title: '', detail: '', resolution: 'FIXED', note: '' })
    setAction(next)
  }

  async function run(work: () => Promise<unknown>, message: string) {
    setBusy(true)
    setFormError('')
    try {
      await work()
      setAction(null)
      setNotice(message)
      await load()
    } catch (reason) {
      setFormError(plainError(reason))
    } finally {
      setBusy(false)
    }
  }

  function submitAction(event: FormEvent) {
    event.preventDefault()
    if (!action || busy || action.kind === 'wifi' || action.kind === 'sensor-move' || action.kind === 'move' || action.kind === 'retire') return
    if (action.kind === 'report') {
      if (!form.title.trim()) { setFormError('请写一句哪里不对，例如“盒子不亮灯”'); return }
      void run(() => deviceApi.report(client, org, action.device, form.title.trim(), form.detail.trim()), `已报修：${deviceName(action.device)}`)
    } else {
      void run(() => deviceApi.complete(client, org, action.order, form.resolution, form.note.trim()), '维修已完成')
    }
  }

  // 换塘（盒子 / 探头）有自己的对话框，这里只管报修与完成维修
  const formAction = action && (action.kind === 'report' || action.kind === 'complete') ? action : null
  const title = !formAction ? '' : formAction.kind === 'report' ? `报修 · ${deviceName(formAction.device)}` : `完成维修 · ${formAction.order.title}`
  const closeAction = () => { if (!busy) setAction(null) }

  const meta = (d: Device) => [
    !d.installed && d.retirement ? `${d.retirement.label} · ${shortTime(d.retirement.occurred_at)}` : '',
    d.last_data_at ? `最后数据 ${shortTime(d.last_data_at)}` : '',
    d.last_contact_at ? `最近联系 ${shortTime(d.last_contact_at)}` : '',
    d.kind === 'GATEWAY' && d.installed && !d.link_state && !probeCount.get(d.gateway_id) ? '还没有探头' : '',
  ].filter(Boolean).join(' · ')
  /** 一行设备（盒子卡的标题行，或卡内的一只探头）：内容与操作沿用原来的设备行。 */
  const renderRow = (d: Device) => (
    <div className="board-row device-row" role="group" aria-label={deviceTitle(d)}
      data-tone={d.scrapped ? 'neutral' : toneOf(d)} data-retired={d.retirement ? d.retirement.disposition : undefined}>
      <div className="board-row__main">
        {/* 设备名是数据内容：换行显示，不省略 */}
        <span className="board-row__title device-row__name">{deviceTitle(d)}</span>
        {/* 在哪口塘由组标题说明、未安装由状态标签说明，行上不再重复 */}
        {meta(d) && <p className="board-row__meta">{meta(d)}</p>}
      </div>
      <div className="board-row__tags">
        {d.needs_review && <Pill tone="warn" dot={false}>安装记录待核对</Pill>}
        {d.config_pending && <Pill tone="warn" dot={false} title={canSync ? '换盒后的采集配置还没同步，同步前探头不会出数据' : '换盒后的采集配置还没同步，需要有采集配置权限的人点“同步配置”'}>配置待同步</Pill>}
        {d.open_orders > 0 && <Pill tone="info" dot={false}>{`${d.open_orders} 张维修单`}</Pill>}
        {d.retirement
          ? <Pill tone="neutral">{d.retirement.label}</Pill>
          : <Pill tone={toneOf(d)}>{d.link_state_label ?? d.data_status_label}</Pill>}
      </div>
      <div className="board-row__actions">
        {/* 行上的快捷入口：盒子加探头（还没装好的不给）；探头从未收到数据时看原因 */}
        {canAddProbe && d.kind === 'GATEWAY' && d.installed && d.link_state !== 'NOT_SET_UP' && probePreset(d, 'probes') && <Button size="sm" variant={probeCount.get(d.gateway_id) ? 'secondary' : 'primary'} aria-label={`加探头：${deviceTitle(d)}`} onClick={() => openGuide({ kind: 'probe', preset: probePreset(d, 'probes') })}>加探头</Button>}
        {canAddProbe && d.kind === 'SENSOR' && d.data_status === 'NO_DATA' && probePreset(d, 'check') && <Button size="sm" aria-label={`查看为什么没数据：${deviceTitle(d)}`} onClick={() => openGuide({ kind: 'probe', preset: probePreset(d, 'check') })}>查看为什么没数据</Button>}
        {canSync && d.config_pending && Boolean(d.pending_changes?.length) && <Button size="sm" variant="primary" loading={syncing === d.device_id} disabled={Boolean(syncing) && syncing !== d.device_id} aria-label={`同步配置：${deviceTitle(d)}`} onClick={() => void sync(d)}>同步配置</Button>}
        {!d.scrapped && <Button size="sm" onClick={() => open({ kind: 'report', device: d })}>报修</Button>}
        {/* 不在塘里的盒子（含已拆回）：同一个对话框，叫“装到塘” */}
        {d.can_move && <Button size="sm" aria-label={`${d.installed ? '换塘' : '装到塘'}：${deviceTitle(d)}`} onClick={() => open({ kind: 'move', device: d })}>{d.installed ? '换塘' : '装到塘'}</Button>}
        {canHandle && d.kind === 'SENSOR' && d.installed && d.expected != null && <Button size="sm" aria-label={`换塘：${deviceTitle(d)}`} onClick={() => open({ kind: 'sensor-move', device: d })}>换塘</Button>}
        {d.kind === 'GATEWAY' && (() => {
          const wifi = canAddBox && !d.scrapped, retire = d.can_retire && d.expected != null
          return (wifi || retire) && <MoreMenu device={d} onWifi={wifi ? () => open({ kind: 'wifi', device: d }) : undefined}
            onRetire={retire ? disposition => open({ kind: 'retire', device: d, disposition }) : undefined} />
        })()}
      </div>
    </div>
  )

  return (
    <section className="board device-board">
      {view && user ? (
        <Suspense fallback={<Loading label="正在打开…" />}>
          {view.kind === 'box'
            ? <InstallWizard user={user} companyId={org} onExit={closeView} onBoxReady={canAddProbe ? ready => setView({ kind: 'probe', preset: { mode: 'probes', stationId: ready.base.id, unitId: ready.unitId, gatewayId: ready.gatewayId, gatewayName: ready.gatewayName } }) : undefined} />
            : <AddProbeGuide user={user} companyId={org} preset={view.preset} onExit={closeView} onAddBox={canAddBox ? () => setView({ kind: 'box' }) : undefined} />}
        </Suspense>
      ) : <>
      <PageHeader title="设备中心" description="盒子和探头有没有在传数据、哪里要修，都在这里。"
        actions={canAddBox || canAddProbe ? <>
          {canAddBox && <Button variant="primary" onClick={() => openGuide({ kind: 'box' })}>加盒子</Button>}
          {canAddProbe && <Button variant="primary" onClick={() => openGuide({ kind: 'probe' })}>加探头</Button>}
        </> : undefined} />
      {companies && companies.length > 1 && (
        <Toolbar label="筛选">
          <Select label="公司" value={org} placeholder="请选择公司" onChange={e => void choose(e.target.value)}
            options={companies.map(c => ({ value: c.organization_id, label: c.name }))} />
        </Toolbar>
      )}
      {error && <ErrorState title="没有读取成功" message={error} compact />}
      {companies && companies.length > 1 && !org && !error && <EmptyState title="请先选择公司" description="在上方“公司”里选一家公司后显示它的设备。" compact />}
      {org && board && (
        <>
          {/* 状态卡：数字随基地 / 塘口变化；点一下只看这个状态，再点取消 */}
          <div className="ds-kpi-grid device-summary" role="group" aria-label="按状态筛选">
            {STATUS_CARDS.map(({ key, label, tone }) => {
              const n = key === 'ORDERS' ? counts.open_orders : counts[key]
              return (
                <button key={key} type="button" className="ds-kpi device-status" data-tone={tone(n)} aria-pressed={filters.status === key} aria-label={`${label} ${n}`}
                  onClick={() => { patchFilters({ status: filters.status === key ? '' : key }); setTab('devices') }}>
                  <span className="ds-kpi__label"><Truncate text={label} /></span>
                  <span className="ds-kpi__value"><span className="ds-kpi__num">{n}</span></span>
                </button>
              )
            })}
          </div>
          <Tabs label="设备中心功能" idPrefix="device-board" value={tab} onChange={key => { setTab(key as Tab); setNotice('') }}
            items={[{ key: 'devices', label: '设备' }, { key: 'orders', label: orders?.length ? `维修单（${orders.length}）` : '维修单' }]} />
          {notice && <p className="board-notice" role="status">{notice}</p>}
          {syncError && <p className="board-error" role="alert">{syncError}</p>}
          {tab === 'devices' && (
            <div className="board-panel" {...tabPanelProps('device-board', 'devices')}>
              {/* 筛选：基地 → 塘口、类型、搜索；手机宽度下折叠成一个“筛选”按钮 */}
              <div className="device-filters" data-open={filtersOpen || undefined}>
                <Button className="device-filters__toggle" aria-expanded={filtersOpen} aria-controls={filterId} onClick={() => setFiltersOpen(v => !v)}>{folded ? `筛选（${folded}）` : '筛选'}</Button>
                <div id={filterId} className="device-filters__fields">
                  <Toolbar label="设备筛选">
                    <Select label="基地" value={filters.station} placeholder="全部基地" options={stationOptions} onChange={e => patchFilters({ station: e.target.value, unit: '' })} />
                    <Select label="塘口" value={filters.unit} placeholder="全部塘口" options={pondOptions} disabled={!filters.station || filters.station === NO_STATION} onChange={e => patchFilters({ unit: e.target.value })} />
                    <div className="ds-field">
                      <div className="ds-field__grid">
                        <span className="ds-label" aria-hidden="true">类型</span>
                        <div className="ds-field__control"><Segmented label="类型" options={KIND_OPTIONS} value={filters.kind} onChange={value => patchFilters({ kind: value as KindFilter })} /></div>
                      </div>
                    </div>
                    <TextField label="搜索" type="search" value={filters.q} placeholder="名称、型号、地址" onChange={e => patchFilters({ q: e.target.value })} />
                  </Toolbar>
                </div>
              </div>
              <Toolbar>
                <Checkbox label="只看有问题的设备" checked={problemsOnly} onChange={e => setProblemsOnly(e.target.checked)} />
                {(showScrapped || Boolean(board.summary.scrapped)) && <Checkbox label={`显示已报废${board.summary.scrapped ? `（${board.summary.scrapped}）` : ''}`} checked={showScrapped} onChange={e => setShowScrapped(e.target.checked)} />}
              </Toolbar>
              {!groups.length && (!board.items.length
                ? <EmptyState title="还没有设备" description={canAddBox ? '新盒子请点右上角“加盒子”，装好后再“加探头”。' : '新盒子请联系管理员安装。'} compact />
                : filtering
                  ? <EmptyState title="没有符合条件的设备" action={<Button size="sm" onClick={clearFilters}>清除筛选</Button>} compact />
                  : <EmptyState title="没有异常设备" compact />)}
              {/* 默认排列：按塘口分组，每个盒子一张卡，卡内是它的探头 */}
              {groups.length > 0 && (
                <ul className="board-list device-rows" aria-label="设备列表">
                  {groups.map(g => (
                    <li key={g.key} className="device-group">
                      <h2 className="device-group__title" id={`${filterId}-${g.key}`}>{groupTitle(g)}</h2>
                      <ul className="device-cards" aria-labelledby={`${filterId}-${g.key}`}>
                        {g.cards.map(card => (
                          <li key={card.key} className="device-card">
                            {card.box ? renderRow(card.box) : (
                              <div className="board-row device-row device-row--orphan" role="group" aria-label={card.gatewayId ? `盒子 #${shortId(card.gatewayId)}` : '没有接盒子的探头'}>
                                <div className="board-row__main"><span className="board-row__title device-row__name">{card.gatewayId ? `盒子 #${shortId(card.gatewayId)}` : '没有接盒子的探头'}</span></div>
                              </div>
                            )}
                            {card.probes.length > 0 && (
                              <ul className="device-card__probes" aria-label={`${card.box ? deviceTitle(card.box) : '这个盒子'}上的探头`}>
                                {card.probes.map(p => <li key={p.device_id}>{renderRow(p)}</li>)}
                              </ul>
                            )}
                          </li>
                        ))}
                      </ul>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {tab === 'orders' && (
            <div className="board-panel" {...tabPanelProps('device-board', 'orders')}>
              {!orders?.length && <EmptyState title="没有待处理的维修单" compact />}
              <ul className="board-list" aria-label="维修单">
                {orders?.map(o => (
                  <li key={o.order_id} className="board-row" data-tone={o.status === 'OPEN' ? 'crit' : 'warn'}>
                    <div className="board-row__main">
                      <span className="board-row__title"><Truncate text={o.title} /></span>
                      <p className="board-row__meta">{names.get(o.device_id) ?? '设备'} · {shortTime(o.created_at)} 报修{o.detail ? ` · ${o.detail}` : ''}</p>
                    </div>
                    <div className="board-row__tags"><Pill tone={o.status === 'OPEN' ? 'crit' : 'warn'}>{o.status_label}</Pill></div>
                    {canHandle ? (
                      <div className="board-row__actions">
                        {o.status === 'OPEN' && <Button size="sm" disabled={busy}
                          onClick={() => void run(() => deviceApi.start(client, org, o), `已开始维修：${o.title}`)}>开始维修</Button>}
                        <Button size="sm" variant="primary" disabled={busy} onClick={() => open({ kind: 'complete', order: o })}>完成维修</Button>
                      </div>
                    ) : <span />}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}
      {org && !board && !error && <Loading label="正在读取设备…" />}

      {action?.kind === 'move' && board && (
        <BoxMoveDialog client={client} org={org} device={action.device} items={board.items} canSync={canSync}
          units={units.map(u => ({ unit_id: String(u.unit_id), name: String(u.name ?? ''), station_id: u.station_id == null ? null : String(u.station_id), unit_type: u.unit_type == null ? null : String(u.unit_type) }))}
          onClose={() => setAction(null)} onDone={message => { setAction(null); setNotice(message); void load() }} />
      )}
      {action?.kind === 'wifi' && (
        <Suspense fallback={null}>
          <BoxWifiDialog device={action.device} onClose={() => setAction(null)} onDone={message => { setAction(null); setNotice(message) }} />
        </Suspense>
      )}
      {action?.kind === 'retire' && board && (
        <BoxRetireDialog client={client} org={org} device={action.device} disposition={action.disposition} items={board.items}
          onClose={() => setAction(null)} onDone={message => { setAction(null); setNotice(message); void load() }} />
      )}
      {action?.kind === 'sensor-move' && (
        <SensorMoveDialog client={client} org={org} device={action.device} canSync={canSync} unitTypes={Object.fromEntries((bootstrap?.units ?? []).map(u => [String(u.unit_id), String(u.unit_type ?? '')]))} onClose={() => setAction(null)}
          onDone={message => { setAction(null); setNotice(message); void load() }} />
      )}
      <Dialog open={Boolean(formAction)} onClose={closeAction} title={title} closeOnScrim={!busy}
        footer={<>
          <Button onClick={closeAction} disabled={busy}>取消</Button>
          <Button variant="primary" type="submit" form={formId} loading={busy}>{busy ? '保存中…' : '保存'}</Button>
        </>}>
        {formAction && (
          <form id={formId} className="board-form" onSubmit={submitAction} noValidate>
            {formAction.kind === 'report' && (
              <>
                <TextField label="哪里不对" value={form.title} maxLength={100} onChange={e => setForm({ ...form, title: e.target.value })} placeholder="例如：盒子不亮灯、溶氧一直是 0" />
                <Textarea label="补充说明（可不填）" value={form.detail} maxLength={2000} onChange={e => setForm({ ...form, detail: e.target.value })} />
              </>
            )}
            {formAction.kind === 'complete' && (
              <>
                <fieldset className="board-choices">
                  <legend>处理结果</legend>
                  {(Object.keys(resolutionLabels) as Resolution[]).map(r => (
                    <label key={r} className="ds-check"><input type="radio" className="ds-check__input" name="resolution" checked={form.resolution === r} onChange={() => setForm({ ...form, resolution: r })} /><Truncate text={resolutionLabels[r]} /></label>
                  ))}
                </fieldset>
                <TextField label="备注（可不填）" value={form.note} maxLength={2000} onChange={e => setForm({ ...form, note: e.target.value })} />
              </>
            )}
            {formError && <p className="board-error" role="alert">{formError}</p>}
          </form>
        )}
      </Dialog>
      </>}
    </section>
  )
}
