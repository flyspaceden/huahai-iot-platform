// 基地页：抬头和更多菜单，塘和地块（一张列表）、气象站、摄像头三段。每次改完重读这个基地。
import { Component, lazy, Suspense, useCallback, useContext, useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import type { AdminPage } from '../AdminSidebar'
import type { FarmClient } from '../api/farm'
import { Button, Drawer, EmptyState, ErrorState, ListFrame, Loading, PageHeader, Pill, useListView } from '../design'
import { useShowRow } from '../farmUnitList'
import { readingText } from '../devices/box/Line'
import { actionLabel, canDo, openAccessCheck, openDevice, openInstall, useDeviceAccess, type DeviceAction } from '../devices/devices.api'
import { stateTone } from '../devices/stateTone'
import { companyFunctionAccess, operationAllowed } from '../functionPermissions'
import MoreMenu from '../MoreMenu'
import { PermissionContext } from '../PermissionContext'
import { plainError } from '../pondBoard/api'
import StationWeatherSources from '../StationWeatherSources'
import BaseDrawer from './BaseDrawer'
import { RangeDrawer, StopBaseDialog } from './BaseSettings'
import GroupsDrawer from './GroupsDrawer'
import { matches } from '../devices/PickList'
import { baseAddress, notFound, openBase, placesApi, TRY_AGAIN, useCommand, type BaseDetail, type Unit, type UnitBox, type WeatherStation } from './places.api'
import SoilEntriesDrawer from './SoilEntriesDrawer'
import Stopped from './Stopped'
import UnitDrawer, { areaText } from './UnitDrawer'

const BaseCameras = lazy(() => import('../fieldCameras/BaseCameras'))

type Kind = 'POND' | 'FIELD'
const byName = (a: Unit, b: Unit) => a.name.localeCompare(b.name, 'zh-CN', { numeric: true }) || (a.unit_id < b.unit_id ? -1 : 1)
type Panel = 'location' | 'range' | 'weather' | 'groups' | 'stop' | { create: Kind } | { edit: Unit } | { soil: Unit }
const KINDS: Record<Kind, { title: string; create: string }> = { POND: { title: '塘', create: '新建塘' }, FIELD: { title: '地块', create: '新建地块' } }

export interface BasePageProps {
  client: FarmClient; org: { id: string; name: string }; stationId: string; roles: readonly string[]
  /** 这家公司的农事权限。 */
  permissions: ReadonlySet<string>; isOwner: boolean
  /** 在后台里切到别的页面；没有时按普通链接打开。 */
  onOpen?: (page: AdminPage) => void
}

export default function BasePage({ client, org, stationId, roles, permissions, isOwner, onOpen }: BasePageProps) {
  const access = useContext(PermissionContext), device = useDeviceAccess(permissions)
  const [base, setBase] = useState<BaseDetail | null>(null)
  const [problem, setProblem] = useState<'' | 'missing' | 'stale' | { message: string }>('')
  const [panel, setPanel] = useState<Panel | null>(null)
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
  const can = (action: DeviceAction) => active && canDo(device, org.id, action)
  const canSeeWeather = isOwner || permissions.has('iot.weather.read') || permissions.has('iot.weather.configure')
  const unitsOf = (kind: Kind) => base.units.filter(unit => unit.unit_type === kind).sort(byName)
  const units = { POND: unitsOf('POND'), FIELD: unitsOf('FIELD') }
  const kinds = (['POND', 'FIELD'] as const).filter(kind => units[kind].length)
  // 可以看摄像头的地块：在用的，加上已停用但还有视角对着的
  const cameraFields = units.FIELD.filter(unit => unit.status === 'ACTIVE' || unit.has_cameras)
  // 摄像头一段：有过相机就显示；还没有时，基地在用、有在用的地块、又有盒子也显示，好直接登记。平台没有这个功能（null）不显示
  // 看不到设备（boxes 为 null）但能登记的也显示：没有盒子时登记表自己会提示
  const hasBoxes = base.units.some(unit => !!unit.boxes?.length) || !!base.station_boxes?.length
    || permissions.has('structure.unit.update') && base.station_boxes === null && base.units.every(unit => unit.boxes === null)
  const showCameras = cameraFields.length > 0 && base.cameras != null && (base.cameras > 0 || active && hasBoxes && units.FIELD.some(unit => unit.status === 'ACTIVE'))
  const located = base.latitude != null && base.longitude != null

  const items: Array<{ label: string; panel: Panel | 'add-weather'; danger?: boolean }> = !active ? [] : [
    ...(canEditBase ? [{ label: '名称和位置', panel: 'location' as const }] : []),
    ...(canCreate && kinds.length === 1 ? (['POND', 'FIELD'] as const).filter(kind => kind !== kinds[0]).map(kind => ({ label: KINDS[kind].create, panel: { create: kind } })) : []),
    ...(can('ADD_PROBE') ? [{ label: '加气象站', panel: 'add-weather' as const }] : []),
    ...(canSeeWeather ? [{ label: '气象站', panel: 'weather' as const }] : []),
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
  const boxPage = (gatewayId: string) => link('device', { device_id: gatewayId })
  const weather = base.weather_stations
  // 单独装在基地上的盒子：气象站已经列出来、又没事要做的，不再单列一行
  const alone = (base.station_boxes ?? []).filter(box => box.attention || !weather?.some(item => item.gateway_id === box.gateway_id))
  const groupName = (unit: Unit) => groups.length > 1 ? base.groups.find(group => group.group_id === unit.group_id)?.name : undefined
  const unitRow = (unit: Unit) => <UnitRow key={unit.unit_id} unit={unit} group={groupName(unit)}
    box={box => <BoxLine key={box.gateway_id} unit={unit} box={box} named={unit.boxes!.length > 1} page={boxPage(box.gateway_id)} stationId={stationId} can={action => unit.status === 'ACTIVE' && can(action)} onTroubleshoot={() => openAccessCheck(box)} />}
    addBox={can('ADD_BOX') && unit.status === 'ACTIVE' ? link('add-box', { station_id: stationId, unit_id: unit.unit_id }) : undefined}>
    {unit.unit_type === 'FIELD' && unit.status === 'ACTIVE' && permissions.has('lab.edit') && <Button variant="text" size="sm" aria-label={`${unit.name}化验值`} onClick={() => setPanel({ soil: unit })}>化验值</Button>}
    {unit.status !== 'ACTIVE' ? permissions.has('structure.unit.update') && <RestoreUnit client={client} org={org.id} unit={unit} read={read} onSaved={changed} />
      : canEditUnit && <Button variant="text" size="sm" aria-label={`修改${unit.name}`} onClick={() => setPanel({ edit: unit })}>修改</Button>}
  </UnitRow>

  return <section className="places">
    {back}
    <PageHeader className="places-base-head" title={base.name} description={<>
      {address && <span>{address}</span>}
      {!located && <span className="places-head-line">还没有地图位置{active && canEditBase && <Button variant="text" size="sm" onClick={() => setPanel('location')}>去选</Button>}</span>}
      {!active && <span className="places-head-line"><Pill>{neverEnabled ? '还没启用' : '已停用'}</Pill></span>}
    </>} actions={active ? items.length > 0 && <MoreMenu items={items.map(item => ({ ...item, onSelect: () => { if (item.panel === 'add-weather') openInstall('add-weather', { station_id: stationId }); else setPanel(item.panel) } }))} />
      : canEditBase && <EnableBase base={base} label={neverEnabled ? '再试一次' : '恢复'} read={read} onSaved={changed} />} />
    {problem === 'stale' && <p role="status" className="places-notice">已保存，最新内容没有读出来。<Button variant="text" size="sm" onClick={changed}>重新读取</Button></p>}
    {!kinds.length && (canCreate ? <div className="places-first">
      <h2>这个基地先建什么？</h2>
      <div>{(['POND', 'FIELD'] as const).map(kind => <button type="button" key={kind} onClick={() => setPanel({ create: kind })}><KindIcon kind={kind} />{KINDS[kind].title}</button>)}</div>
    </div> : <EmptyState title="还没有塘和地块" />)}
    {kinds.length > 0 && <Units stationId={stationId} kinds={kinds} units={kinds.flatMap(kind => units[kind])} groupName={groupName} row={unitRow}
      actions={canCreate && kinds.map(kind => <Button key={kind} onClick={() => setPanel({ create: kind })}>{KINDS[kind].create}</Button>)} />}
    {weather && (weather.length > 0 || alone.length > 0 || base.weather_sources > 0) && <section className="places-section" aria-label="气象站">
      <header><h2>气象站</h2></header>
      {base.weather_full && canSeeWeather && <p className="places-notice"><span>气象来源已满 30 个，新加的没算进去</span><Button variant="text" size="sm" aria-label="设置气象站" onClick={() => setPanel('weather')}>设置</Button></p>}
      {weather.length > 0 || alone.length > 0 ? <ul className="places-rows">{alone.map(box => <li key={box.gateway_id} className="places-station"><div className="places-unit__name"><strong>{box.name ?? '盒子'}</strong></div>
        <BoxLine unit={{ name: box.name ?? '盒子' }} box={box} named={false} page={boxPage(box.gateway_id)} stationId={stationId} can={can} onTroubleshoot={() => openAccessCheck(box)} /></li>)}{weather.map(item => <WeatherRow key={item.device_id} item={item} page={boxPage(item.gateway_id)} />)}</ul> : <div className="places-rows places-weather"><Pill>已设置</Pill>{canSeeWeather && <Button variant="text" size="sm" aria-label="查看气象站" onClick={() => setPanel('weather')}>查看</Button>}</div>}
    </section>}
    {showCameras && <CamerasBoundary><Suspense fallback={<CamerasShell><Loading compact /></CamerasShell>}>
      <BaseCameras client={client} company={org.id} units={cameraFields} canEdit={active && permissions.has('structure.unit.update')} />
    </Suspense></CamerasBoundary>}

    {panel === 'location' && <BaseDrawer base={base} org={org} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'range' && <RangeDrawer base={base} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'stop' && <StopBaseDialog base={base} reread={read} onSaved={saved} onClose={close} />}
    {panel === 'groups' && <GroupsDrawer client={client} org={org.id} base={base} canCreate={permissions.has('structure.group.create')} canRename={permissions.has('structure.group.update')} reread={read} onChanged={changed} onClose={close} />}
    {panel === 'weather' && <Drawer open title="气象站" description={base.name} onClose={() => { close(); void load(false) }} closeOnScrim={false} panelClassName="places-drawer">
      <WeatherSources client={client} company={org.id} station={stationId} name={base.name} permissions={permissions} isOwner={isOwner} />
    </Drawer>}
    {typeof panel === 'object' && panel && 'soil' in panel && <SoilEntriesDrawer client={client} org={org.id} unit={panel.soil} onClose={close} />}
    {typeof panel === 'object' && panel && !('soil' in panel) && <UnitDrawer client={client} org={org.id} base={base} kind={'create' in panel ? panel.create : panel.edit.unit_type} unit={'edit' in panel ? panel.edit : null}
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

/** 换算成平方米再比；没填、单位认不出的排在最后。 */
const SQUARE_METRES: Record<string, number> = { 亩: 10000 / 15, 公顷: 10000, 平方米: 1 }
const areaOf = (unit: Unit) => unit.area_value ? Number(unit.area_value) * (SQUARE_METRES[unit.area_unit ?? ''] ?? Number.NaN) : null
const STATES = [{ value: 'NEED', label: '要处理' }, { value: 'GOOD', label: '正常' }, { value: 'NONE', label: '没有设备' }]
const stateOf = ({ boxes }: Unit) => boxes && (!boxes.length ? 'NONE' : boxes.some(box => box.attention) ? 'NEED' : 'GOOD')

/** units：这个基地全部的塘和地块，塘在前、各按名称排好。 */
function Units({ stationId, kinds, units, groupName, row, actions }: { stationId: string; kinds: Kind[]; units: Unit[]; groupName: (unit: Unit) => string | undefined; row: (unit: Unit) => ReactNode; actions: ReactNode }) {
  const both = kinds.length > 1, title = kinds.map(kind => KINDS[kind].title).join('和')
  const texts = (unit: Unit) => [unit.name, unit.code, unit.raising, unit.crop_name, groupName(unit)]
  const active = units.filter(unit => unit.status === 'ACTIVE')
  const list = useListView(active, {
    id: 'bases.units', scope: stationId, natural: both ? '塘在前，按名称' : '按名称',
    text: texts,
    filters: {
      ...(both ? { kind: { all: '全部', label: '塘或地块', kind: 'chips' as const, of: (unit: Unit) => unit.unit_type, options: kinds.map(kind => ({ value: kind, label: KINDS[kind].title })) } } : {}),
      // 看不到设备的人没有这一项
      ...(units.some(unit => unit.boxes) ? { state: { all: '全部状态', of: stateOf, options: STATES } } : {}),
    },
    sorts: { area: { label: '面积', of: areaOf, first: 'desc' } },
  })
  // 刚建的可能排在后面几页，也可能被筛选挡住：翻到它那一页
  const show = useShowRow(list, active, unit => unit.unit_id)
  const known = useRef(new Set(units.map(unit => unit.unit_id)))
  useEffect(() => {
    const added = units.find(unit => !known.current.has(unit.unit_id))
    units.forEach(unit => known.current.add(unit.unit_id))
    if (added) show(added.unit_id)
  }, [units]) // eslint-disable-line react-hooks/exhaustive-deps
  // 停用的跟着同一个搜索框和“塘 / 地块”
  const kind = list.filters.find(filter => filter.key === 'kind')?.value
  const stopped = units.filter(unit => unit.status !== 'ACTIVE' && (!kind || unit.unit_type === kind) && matches(list.query.trim(), texts(unit)))
  return <section className="places-section" aria-label={title}>
    <header><h2>{title}</h2>{actions && <div className="places-section__actions">{actions}</div>}</header>
    {list.all! > 0 && <ListFrame list={list} label={title} unit="个" search="名称、养的品种" sortable><ul className="places-rows">{list.rows.map(row)}</ul></ListFrame>}
    <Stopped id="bases.units.stopped" scope={stationId} name="已停用的" unit="个" items={stopped}>{items => items.map(row)}</Stopped>
  </section>
}

type Link = { href: string; onClick: (event: MouseEvent<HTMLAnchorElement>) => void }
/** 一台盒子：点状态进盒子页，后面的按钮直接去做该做的那件事。 */
function BoxLine({ unit, box, stationId, named, page, can, onTroubleshoot }: { unit: { unit_id?: string; name: string }; box: UnitBox; stationId: string; named: boolean; page: Link; can: (action: DeviceAction) => boolean; onTroubleshoot: () => void }) {
  const next = box.next_action
  // 状态正常、只是有事没做完：说那件事，不写“正常”
  const say = box.state_text ?? box.notices[0]?.text, pending = box.state === 'NORMAL' && box.attention
  const offered = next && can(next) && (next !== 'RESUME_INSTALL' || box.onboarding?.mine || box.onboarding?.restartable) && (next !== 'READ_NOW' || box.next_device_id)
  const go = () => {
    if (next === 'ADD_PROBE') openInstall('add-probe', { device_id: box.gateway_id })
    else if (next === 'RESUME_INSTALL') openInstall('add-box', { station_id: stationId, unit_id: unit.unit_id, device_id: box.gateway_id })
    else if (next === 'TROUBLESHOOT') onTroubleshoot()
    else if (next) openDevice(box.gateway_id, false, next)
  }
  return <div className="places-boxline">
    <a className="places-box" {...page} aria-label={[unit.name, box.name, pending ? say : box.label].filter(Boolean).join(' ')}>
      {(named || pending) && <span>{box.name ?? '盒子'}</span>}{!pending && <Pill tone={stateTone(box.state)}>{box.label}</Pill>}
    </a>
    {say && <span>{say}</span>}
    {offered ? <Button size="sm" aria-label={`${actionLabel[next]}：${box.name ?? unit.name}`} onClick={go}>{actionLabel[next]}</Button>
      : next === 'TROUBLESHOOT' && <span className="places-muted">请联系平台</span>}
  </div>
}

function WeatherRow({ item, page }: { item: WeatherStation; page: Link }) {
  return <li className="places-station">
    <div className="places-unit__name"><a className="places-box" {...page}>{item.name}</a><span className="places-muted">{[item.gateway_name, item.unit_id && item.unit_name].filter(Boolean).join(' / ')}</span></div>
    <div className="places-boxline"><Pill tone={stateTone(item.state)}>{item.state_label}</Pill>
      {item.readings.map(reading => <span key={reading.channel_id}><span className="places-muted">{reading.label}</span> <span className="ds-num">{readingText(reading)}</span></span>)}</div>
  </li>
}

function UnitRow({ unit, group, box, addBox, children }: { unit: Unit; group?: string; box: (box: UnitBox) => ReactNode; addBox?: Link; children: ReactNode }) {
  const what = unit.unit_type === 'FIELD' ? unit.crop_name : unit.raising ?? (unit.cycle_open === null ? '' : unit.cycle_open ? '在养' : '空塘')
  const boxes = unit.boxes ?? []
  return <li className="places-unit">
    <div className="places-unit__name"><strong>{unit.name}</strong>{group && <span className="places-muted">{group}</span>}</div>
    <span className="places-unit__what">{what}</span>
    <span className="places-unit__area ds-num">{areaText(unit)}</span>
    <div className="places-unit__boxes">{boxes.length ? boxes.map(box) : unit.boxes && <span className="places-muted">没有设备</span>}</div>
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

function KindIcon({ kind }: { kind: Kind }) {
  return <svg viewBox="0 0 24 24" aria-hidden="true">{kind === 'POND'
    ? <path d="M3 8c3-2 6 2 9 0s6 2 9 0M3 13c3-2 6 2 9 0s6 2 9 0M3 18c3-2 6 2 9 0s6 2 9 0" />
    : <path d="M4 5h16v14H4zM4 12h16M12 5v14" />}</svg>
}
