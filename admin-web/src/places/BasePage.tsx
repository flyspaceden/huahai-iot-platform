// 基地页：抬头和更多菜单，塘、地块、气象站、摄像头四段。每次改完重读这个基地。
import { Component, lazy, Suspense, useCallback, useContext, useEffect, useId, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'
import { adminPageAllowed, type AdminPage } from '../AdminSidebar'
import type { FarmClient } from '../api/farm'
import { Button, Drawer, EmptyState, ErrorState, IconButton, Loading, PageHeader, Pill } from '../design'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import { PermissionContext } from '../PermissionContext'
import { plainError } from '../pondBoard/api'
import StationWeatherSources from '../StationWeatherSources'
import BaseDrawer from './BaseDrawer'
import { RangeDrawer, StopBaseDialog } from './BaseSettings'
import GroupsDrawer from './GroupsDrawer'
import { baseAddress, notFound, openBase, placesApi, TRY_AGAIN, useCommand, type BaseDetail, type Unit, type UnitBox } from './places.api'
import UnitDrawer, { areaText } from './UnitDrawer'

const BaseCameras = lazy(() => import('../fieldCameras/BaseCameras'))

type Kind = 'POND' | 'FIELD'
const byName = (a: Unit, b: Unit) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }) || (a.unit_id < b.unit_id ? -1 : 1)
type Panel = 'location' | 'range' | 'weather' | 'groups' | 'stop' | { create: Kind } | { edit: Unit }
const KINDS: Record<Kind, { title: string; create: string }> = { POND: { title: '塘', create: '新建塘' }, FIELD: { title: '地块', create: '新建地块' } }

export interface BasePageProps {
  client: FarmClient; org: { id: string; name: string }; stationId: string; roles: readonly string[]
  /** 这家公司的农事权限。 */
  permissions: ReadonlySet<string>; isOwner: boolean
  /** 在后台里切到别的页面；没有时按普通链接打开。 */
  onOpen?: (page: AdminPage) => void
}

export default function BasePage({ client, org, stationId, roles, permissions, isOwner, onOpen }: BasePageProps) {
  const access = useContext(PermissionContext)
  const [base, setBase] = useState<BaseDetail | null>(null)
  const [problem, setProblem] = useState<'' | 'missing' | 'stale' | { message: string }>('')
  const [panel, setPanel] = useState<Panel | null>(null)
  /** 从“更多”打开摄像头的次数：还没有相机时也显示这一段，每点一次滚过去一次。 */
  const [cameraFocus, setCameraFocus] = useState(0)
  const ticket = useRef(0)
  /** 重读这个基地；只有最后一次读的结果写到页面上，早先迟到的不盖掉新的。 */
  const read = useCallback(async () => {
    const mine = ++ticket.current
    const fresh = await placesApi.base(client, org.id, stationId)
    if (mine === ticket.current) { setBase(fresh); setProblem('') }
    return fresh
  }, [client, org.id, stationId])
  const load = useCallback(async (changed: boolean) => {
    const mine = ticket.current + 1
    try { await read() } catch (reason) {
      if (mine !== ticket.current) return
      setProblem(notFound(reason) ? 'missing' : changed ? 'stale' : { message: plainError(reason, '这个基地没有读取成功。') })
    }
  }, [read])
  useEffect(() => { void load(false); return () => { ticket.current += 1 } }, [load])

  const back = <Button variant="text" className="places-back" aria-label="返回基地列表" onClick={() => openBase(null)}>‹ 基地</Button>
  if (problem === 'missing') return <section className="places"><EmptyState title="没有找到这个基地" action={<Button onClick={() => openBase(null)}>回到基地列表</Button>} /></section>
  if (!base) return <section className="places">{back}{typeof problem === 'object' ? <ErrorState message={problem.message} onRetry={() => { setProblem(''); void load(false) }} /> : <Loading />}</section>

  const platform = roles.includes('PLATFORM_SUPER_ADMIN')
  // 只看这家公司的权限：别家公司能做的不算
  const mine = platform ? access : companyFunctionAccess(access, org.id)
  const active = base.status === 'ACTIVE'
  const groups = base.groups.filter(group => group.status === 'ACTIVE')
  const canEditBase = base.whole_station && operationAllowed(mine, '/stations/' + encodeURIComponent(base.station_code), 'PATCH', platform || roles.includes('ORG_ADMIN'))
  const canCreate = active && permissions.has('structure.unit.create') && (base.whole_station || groups.some(group => group.can_add))
  const canEditUnit = permissions.has('structure.unit.update') || permissions.has('structure.unit.move_group') && groups.length > 1
  const canAddBox = active && adminPageAllowed('add-box', mine, platform) && operationAllowed(mine, '/gateway-onboardings', 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(role)))
  const canSeeWeather = isOwner || permissions.has('iot.weather.read') || permissions.has('iot.weather.configure')
  const unitsOf = (kind: Kind) => base.units.filter(unit => unit.unit_type === kind).sort(byName)
  const units = { POND: unitsOf('POND'), FIELD: unitsOf('FIELD') }
  const kinds = (['POND', 'FIELD'] as const).filter(kind => units[kind].length)
  // 可以看摄像头的地块：在用的，加上已停用但还有视角对着的
  const cameraFields = units.FIELD.filter(unit => unit.status === 'ACTIVE' || unit.has_cameras)
  const canOpenCameras = active && base.cameras === 0 && base.whole_station && permissions.has('structure.unit.update') && units.FIELD.some(unit => unit.status === 'ACTIVE')
  const located = base.latitude != null && base.longitude != null

  const items: Array<{ label: string; panel: Panel | 'cameras'; danger?: boolean }> = !active ? [] : [
    ...(canEditBase ? [{ label: '名称和位置', panel: 'location' as const }] : []),
    ...(canCreate && kinds.length === 1 ? (['POND', 'FIELD'] as const).filter(kind => kind !== kinds[0]).map(kind => ({ label: KINDS[kind].create, panel: { create: kind } })) : []),
    ...(canSeeWeather ? [{ label: '气象站', panel: 'weather' as const }] : []),
    ...(canOpenCameras ? [{ label: '摄像头', panel: 'cameras' as const }] : []),
    ...(canEditBase && located ? [{ label: '卫星监测范围', panel: 'range' as const }] : []),
    ...(base.whole_station && (permissions.has('structure.group.create') || permissions.has('structure.group.update')) ? [{ label: '分组', panel: 'groups' as const }] : []),
    ...(canEditBase ? [{ label: '停用基地', panel: 'stop' as const, danger: true }] : []),
  ]
  // 建好后没启用成功的基地停在第 1 版；启用过的不止
  const neverEnabled = base.status === 'INACTIVE' && base.version === 1
  const address = baseAddress(base)
  const close = () => setPanel(null)
  const saved = () => { setPanel(null); void load(true) }
  const changed = () => { void load(true) }
  const link = (page: AdminPage, query: Record<string, string>) => ({
    href: '/?' + new URLSearchParams({ workspace: page, company_id: org.id, ...query }),
    onClick: (event: MouseEvent<HTMLAnchorElement>) => {
      if (!onOpen || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
      event.preventDefault()
      window.history.pushState(null, '', event.currentTarget.getAttribute('href'))
      onOpen(page)
    },
  })
  const unitRow = (unit: Unit) => <UnitRow key={unit.unit_id} unit={unit} group={groups.length > 1 ? base.groups.find(group => group.group_id === unit.group_id)?.name : undefined}
    boxLink={link('devices', { device_station: stationId, device_pond: unit.unit_id })}
    addBox={canAddBox && unit.status === 'ACTIVE' ? link('add-box', { station_id: stationId, unit_id: unit.unit_id }) : undefined}>
    {unit.status !== 'ACTIVE' ? permissions.has('structure.unit.update') && <RestoreUnit client={client} org={org.id} unit={unit} read={read} onSaved={changed} />
      : canEditUnit && <Button variant="text" size="sm" aria-label={`修改${unit.name}`} onClick={() => setPanel({ edit: unit })}>修改</Button>}
  </UnitRow>

  return <section className="places">
    {back}
    <PageHeader className="places-base-head" title={base.name} description={<>
      {address && <span>{address}</span>}
      {!located && <span className="places-head-line">还没有地图位置{active && canEditBase && <Button variant="text" size="sm" onClick={() => setPanel('location')}>去选</Button>}</span>}
      {!active && <span className="places-head-line"><Pill>{neverEnabled ? '还没启用' : '已停用'}</Pill></span>}
    </>} actions={active ? items.length > 0 && <MoreMenu items={items.map(item => ({ ...item, onSelect: () => { if (item.panel === 'cameras') setCameraFocus(value => value + 1); else setPanel(item.panel) } }))} />
      : canEditBase && <EnableBase base={base} label={neverEnabled ? '再试一次' : '恢复'} read={read} onSaved={changed} />} />
    {problem === 'stale' && <p role="status" className="places-notice">已保存，最新内容没有读出来。<Button variant="text" size="sm" onClick={changed}>重新读取</Button></p>}
    {!kinds.length && (canCreate ? <div className="places-first">
      <h2>这个基地先建什么？</h2>
      <div>{(['POND', 'FIELD'] as const).map(kind => <button type="button" key={kind} onClick={() => setPanel({ create: kind })}><KindIcon kind={kind} />{KINDS[kind].title}</button>)}</div>
    </div> : <EmptyState title="还没有塘和地块" />)}
    {kinds.map(kind => <UnitSection key={kind} title={KINDS[kind].title} units={units[kind]} row={unitRow}
      action={canCreate && <Button onClick={() => setPanel({ create: kind })}>{KINDS[kind].create}</Button>} />)}
    {base.weather_sources > 0 && <section className="places-section" aria-label="气象站">
      <header><h2>气象站</h2></header>
      <div className="places-rows places-weather"><Pill>已设置</Pill>{canSeeWeather && <Button variant="text" size="sm" aria-label="查看气象站" onClick={() => setPanel('weather')}>查看</Button>}</div>
    </section>}
    {cameraFields.length > 0 && ((base.cameras ?? 0) > 0 || canOpenCameras && cameraFocus > 0) && <CamerasBoundary><Suspense fallback={<CamerasShell><Loading compact /></CamerasShell>}>
      <BaseCameras client={client} company={org.id} units={cameraFields} canEdit={active && permissions.has('structure.unit.update')} focus={cameraFocus} />
    </Suspense></CamerasBoundary>}

    {panel === 'location' && <BaseDrawer base={base} org={org} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'range' && <RangeDrawer base={base} canConfirm={platform} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'stop' && <StopBaseDialog base={base} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'groups' && <GroupsDrawer client={client} org={org.id} base={base} canCreate={permissions.has('structure.group.create')} canRename={permissions.has('structure.group.update')} reread={read} onChanged={changed} onClose={close} />}
    {panel === 'weather' && <Drawer open title="气象站" description={base.name} onClose={() => { close(); void load(false) }} closeOnScrim={false} panelClassName="places-drawer">
      <WeatherSources client={client} company={org.id} station={stationId} name={base.name} permissions={permissions} isOwner={isOwner} />
    </Drawer>}
    {typeof panel === 'object' && panel && <UnitDrawer client={client} org={org.id} base={base} kind={'create' in panel ? panel.create : panel.edit.unit_type} unit={'edit' in panel ? panel.edit : null}
      canUpdate={permissions.has('structure.unit.update')} canMove={permissions.has('structure.unit.move_group')} reread={read} onChanged={changed} onSaved={saved} onClose={close} />}
  </section>
}

const CamerasShell = ({ children }: { children: ReactNode }) => <section className="places-section" aria-label="摄像头"><header><h2>摄像头</h2></header>{children}</section>

/** 摄像头没下载下来或显示出错时只影响这一段。lazy 会记住下载失败，所以只能重新加载页面。 */
class CamerasBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <CamerasShell><ErrorState compact title="摄像头没有打开" onRetry={() => window.location.reload()} retryLabel="重新加载页面" /></CamerasShell> : this.props.children
  }
}

/** 现有的气象站设置按数组引用判断要不要重读，这里保持引用不变。 */
function WeatherSources({ client, company, station, name, permissions, isOwner }: { client: FarmClient; company: string; station: string; name: string; permissions: ReadonlySet<string>; isOwner: boolean }) {
  const [stations] = useState(() => [{ station_id: station, name }])
  const [codes] = useState(() => [...permissions])
  return <StationWeatherSources fixedStation client={client} company={company} stations={stations} permissions={codes} isOwner={isOwner} />
}

function UnitSection({ title, units, row, action }: { title: string; units: Unit[]; row: (unit: Unit) => ReactNode; action: ReactNode }) {
  const [showStopped, setShowStopped] = useState(false)
  const active = units.filter(unit => unit.status === 'ACTIVE'), stopped = units.filter(unit => unit.status !== 'ACTIVE')
  return <section className="places-section" aria-label={title}>
    <header><h2>{title}</h2>{action}</header>
    {active.length > 0 && <ul className="places-rows">{active.map(row)}</ul>}
    {stopped.length > 0 && <div className="places-stopped">
      <Button variant="text" aria-expanded={showStopped} onClick={() => setShowStopped(value => !value)}>{`${showStopped ? '收起' : '看'}已停用的（${stopped.length}）`}</Button>
      {showStopped && <ul className="places-rows">{stopped.map(row)}</ul>}
    </div>}
  </section>
}

type Link = { href: string; onClick: (event: MouseEvent<HTMLAnchorElement>) => void }
function UnitRow({ unit, group, boxLink, addBox, children }: { unit: Unit; group?: string; boxLink: Link; addBox?: Link; children: ReactNode }) {
  const what = unit.unit_type === 'FIELD' ? unit.crop_name : unit.raising ?? (unit.cycle_open === null ? '' : unit.cycle_open ? '在养' : '空塘')
  const boxes = unit.boxes ?? []
  const state = (box: UnitBox) => <a key={box.gateway_id} className="places-box" {...boxLink} aria-label={[unit.name, box.name, box.label].filter(Boolean).join(' ')}>
    {boxes.length > 1 && <span>{box.name ?? '盒子'}</span>}<Pill tone={box.attention ? 'crit' : 'ok'}>{box.label}</Pill>
  </a>
  return <li className="places-unit">
    <div className="places-unit__name"><strong>{unit.name}</strong>{group && <span className="places-muted">{group}</span>}</div>
    <span className="places-unit__what">{what}</span>
    <span className="places-unit__area ds-num">{areaText(unit)}</span>
    <div className="places-unit__boxes">{boxes.length ? boxes.map(state) : unit.boxes && <span className="places-muted">没有设备</span>}</div>
    <div className="places-unit__actions">
      {addBox && unit.boxes?.length === 0 && <a className="ds-btn ds-btn--secondary ds-btn--sm" {...addBox} aria-label={`给${unit.name}加盒子`}><span className="ds-btn__label">加盒子</span></a>}
      {children}
    </div>
  </li>
}

function RestoreUnit({ client, org, unit, read, onSaved }: { client: FarmClient; org: string; unit: Unit; read: () => Promise<BaseDetail>; onSaved: () => void }) {
  const { run, busy, error } = useCommand<object>(key => placesApi.patchUnit(client, org, unit.unit_id, unit.version, { status: 'ACTIVE' }, key),
    async () => (await read()).units.find(item => item.unit_id === unit.unit_id && item.status === 'ACTIVE'), TRY_AGAIN)
  return <>
    <Button variant="text" size="sm" aria-label={`恢复${unit.name}`} loading={busy} onClick={() => { void run().then(result => { if (result) onSaved() }) }}>恢复</Button>
    {error && <p role="alert" className="places-error">{error}</p>}
  </>
}

function EnableBase({ base, label, read, onSaved }: { base: BaseDetail; label: string; read: () => Promise<BaseDetail>; onSaved: () => void }) {
  const { run, busy, error } = useCommand<object>(key => placesApi.setBaseStatus(base.station_code, base.version, 'ACTIVE', key),
    async () => { const fresh = await read(); return fresh.status === 'ACTIVE' ? fresh : undefined }, TRY_AGAIN)
  return <div className="places-enable">
    <Button variant="primary" loading={busy} onClick={() => { void run().then(result => { if (result) onSaved() }) }}>{label}</Button>
    {error && <p role="alert" className="places-error">{error}</p>}
  </div>
}

/** 更多菜单：打开后焦点进菜单，上下键移动，Esc 关掉并把焦点还给按钮。 */
function MoreMenu({ items }: { items: Array<{ label: string; danger?: boolean; onSelect: () => void }> }) {
  const [open, setOpen] = useState(false)
  const id = useId(), root = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null)
  const options = () => [...root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []]
  useEffect(() => {
    if (!open) return
    options()[0]?.focus()
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])
  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return
    if (event.key === 'Tab') return setOpen(false)
    if (event.key === 'Escape') { event.preventDefault(); setOpen(false); trigger.current?.focus(); return }
    const all = options(), at = all.indexOf(document.activeElement as HTMLButtonElement)
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[event.key]
    if (next === undefined) return
    event.preventDefault()
    all[(next + all.length) % all.length]?.focus()
  }
  return <div className="places-menu" ref={root} onKeyDown={onKeyDown}>
    <IconButton ref={trigger} variant="secondary" label="更多" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(value => !value)}
      icon={<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>} />
    {open && <div role="menu" id={id} aria-label="更多">{items.map(item => <button type="button" role="menuitem" tabIndex={-1} key={item.label} className={item.danger ? 'is-danger' : undefined}
      onClick={() => { setOpen(false); trigger.current?.focus(); item.onSelect() }}>{item.label}</button>)}</div>}
  </div>
}

function KindIcon({ kind }: { kind: Kind }) {
  return <svg viewBox="0 0 24 24" aria-hidden="true">{kind === 'POND'
    ? <path d="M3 8c3-2 6 2 9 0s6 2 9 0M3 13c3-2 6 2 9 0s6 2 9 0M3 18c3-2 6 2 9 0s6 2 9 0" />
    : <path d="M4 5h16v14H4zM4 12h16M12 5v14" />}</svg>
}
