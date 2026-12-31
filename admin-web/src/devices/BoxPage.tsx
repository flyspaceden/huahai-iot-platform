// 盒子页：一句话和按钮、提示条、探头、相机、位置、设置、记录、技术详情。状态和该做什么都由后端给，每次改完重读。
import { Component, lazy, Suspense, useCallback, useEffect, useRef, useState, type ComponentType, type ReactNode } from 'react'
import type { FarmClient } from '../api/farm'
import type { Written } from '../boxNetwork'
import { useUnsavedGuard } from '../companySelection'
import { Button, EmptyState, ErrorState, Loading, PageHeader, Pill } from '../design'
import { plainError } from '../pondBoard/api'
import { notFound, useCommand } from '../useCommand'
import BoxPondProvider, { useBoxPondStopped } from './BoxPondProvider'
import { APP_SETTLED, BoxPlace, BoxRecords, BoxSettings, networkWaiting, useUpgrade, type BoxDialog } from './box/BoxCards'
import BoxTechnical from './box/BoxTechnical'
import CheckInstall from './box/CheckInstall'
import { when } from './box/Line'
import ProbeRows, { type ProbeDialog } from './box/ProbeRows'
import { useCameraField } from './box/useCameraField'
import { pendingText } from './box/settingsText'
import WhyDrawer from './box/WhyDrawer'
import { actionLabel, canDo, devicesApi, isPlatformStaff, noticeActionLabel, openAccessCheck, openDevice, openInstall, openNewProbe, type BoxChange, type BoxDetail, type DeviceAccess, type DeviceAction, type NextAction, type Notice, type ProbeDetail, type WorkOrder } from './devices.api'
import { BoxCameraDialog } from './dialogs/BoxCamera'
import { BoxNetworkDialog } from './dialogs/BoxNetwork'
import { BoxProgramDialog } from './dialogs/BoxProgram'
import { BoxWifiDialog } from './dialogs/BoxWifi'
import { BusParamsDialog } from './dialogs/BusParams'
import { CalibrateDialog } from './dialogs/Calibrate'
import { ChangeAddressDialog } from './dialogs/ChangeAddress'
import type { BoxDialogProps, Done } from './dialogs/dialogProps'
import { MoveBoxDialog } from './dialogs/MoveBox'
import { MoveProbeDialog } from './dialogs/MoveProbe'
import { RemoveProbeDialog } from './dialogs/RemoveProbe'
import { RenameDialog } from './dialogs/Rename'
import { ReplaceBoxDialog } from './dialogs/ReplaceBox'
import { ReportDialog } from './dialogs/Report'
import { RetireBoxDialog } from './dialogs/RetireBox'
import { UpgradeDialog } from './dialogs/Upgrade'
import { stateTone } from './stateTone'
import { useAutoRefresh } from './useAutoRefresh'

const BoxCameras = lazy(() => import('../fieldCameras/BoxCameras'))

export type BoxPageProps = { client: FarmClient; org: string; deviceId: string; access: DeviceAccess }

const DIALOGS: Record<BoxDialog | ProbeDialog, ComponentType<BoxDialogProps>> = {
  move: MoveBoxDialog, replace: ReplaceBoxDialog, retire: RetireBoxDialog, rename: RenameDialog, wifi: BoxWifiDialog, network: BoxNetworkDialog, camera: BoxCameraDialog, upgrade: UpgradeDialog, program: BoxProgramDialog, busParams: BusParamsDialog, report: ReportDialog,
  calibrate: CalibrateDialog, address: ChangeAddressDialog, moveProbe: MoveProbeDialog, removeProbe: RemoveProbeDialog,
}
type Panel = 'why' | 'check' | { dialog: BoxDialog | ProbeDialog; probe?: ProbeDetail; order?: WorkOrder }

/** 旧地址带来的“哪一路 + 地址”：找到就展开那只。没带哪一路、又有两只同地址时不猜。 */
function linkedProbe(detail: BoxDetail): string | null {
  const query = new URLSearchParams(window.location.search), bus = query.get('sensor_bus'), address = Number(query.get('sensor_address'))
  if (!address) return null
  const found = detail.probes.filter(probe => probe.address === address && (!bus || probe.bus_id === bus))
  return found.length === 1 ? found[0].device_id : null
}
function dropLink() {
  const query = new URLSearchParams(window.location.search), before = query.size
  for (const key of ['act', 'check', 'sensor_bus', 'sensor_address']) query.delete(key)
  if (query.size !== before) window.history.replaceState(null, '', `${window.location.pathname}?${query}${window.location.hash}`)
}

export function BoxPage({ client, org, deviceId, access }: BoxPageProps) {
  const [detail, setDetail] = useState<BoxDetail | null>(null)
  const [problem, setProblem] = useState<'' | 'missing' | 'stale' | { message: string }>('')
  const [panel, setPanel] = useState<Panel | null>(null), [message, setMessage] = useState<{ text: string; pending?: boolean; /** 换探头：旧的取下了，还要加新的 */ replaced?: ProbeDetail; /** 开始升级那句，做完就收起 */ upgrade?: boolean } | null>(null)
  const [opened, setOpened] = useState<string | null>(null)
  /** 从基地页点“查原因”这类按钮进来要接着做的事。 */
  const [wanted, setWanted] = useState('')
  const [reading, setReading] = useState(false), [read, setRead] = useState<{ probe: string; serial: number } | null>(null)
  const ticket = useRef(0), linked = useRef(false)
  /** 重读这台盒子；只有最后一次读的结果写到页面上。 */
  const reread = useCallback(async () => {
    const mine = ++ticket.current
    const fresh = await devicesApi.box(client, org, deviceId)
    if (mine !== ticket.current) return fresh
    if (!linked.current) { linked.current = true; setOpened(linkedProbe(fresh)); setWanted(new URLSearchParams(window.location.search).get('act') ?? ''); dropLink() }
    setDetail(fresh); setProblem('')
    return fresh
  }, [client, org, deviceId])
  const load = useCallback(async (changed: boolean) => {
    const mine = ticket.current + 1
    try { await reread() } catch (reason) {
      if (mine !== ticket.current) return
      setProblem(notFound(reason) ? 'missing' : changed ? 'stale' : { message: plainError(reason, '这台设备没有读取成功。') })
    }
  }, [reread])
  useEffect(() => { void load(false); return () => { ticket.current += 1 } }, [load])
  // USB 写好后盒子要重启、重新连网，几分钟内才报上来；10 分钟还没来就不再刷，改说还没联系上
  const [written, setWritten] = useState<Written | null>(null)
  useEffect(() => {
    if (!written || written.late) return
    const timer = window.setTimeout(() => setWritten({ ...written, late: true }), 10 * 60_000)
    return () => window.clearTimeout(timer)
  }, [written])
  // 升级、换联网方式是盒子自己做的：做完前隔一会儿看一次，开着弹窗时先不看；没装、已报废的等不到，不看
  const working = !!detail && (!!detail.settings.app && !APP_SETTLED.includes(detail.settings.app.status) || networkWaiting(detail, written)) && detail.box.installed && detail.box.state !== 'SCRAPPED' && !panel
  useAutoRefresh(working, 10_000, () => {
    reread().then(fresh => { if (fresh.settings.app && APP_SETTLED.includes(fresh.settings.app.status)) setMessage(old => old?.upgrade ? null : old) }, () => {})
  })
  const allowUpgrade = !!detail?.unit && canDo(access, org, 'UPGRADE')
  // 看不到地块的人（如没登记在这家公司的平台人员）不挂相机卡片
  const cameraField = useCameraField(client, org, access.farm.has('structure.unit.read') ? detail : null)

  const fromOrders = new URLSearchParams(window.location.search).get('device_view') === 'orders'
  const back = <Button variant="text" className="devices-back" aria-label={fromOrders ? '返回维修单' : '返回设备列表'} onClick={() => openDevice(null)}>‹ {fromOrders ? '维修单' : '设备'}</Button>
  if (problem === 'missing') return <section className="devices"><EmptyState title="没有这台设备，或者你看不到它" action={<Button onClick={() => openDevice(null)}>回到设备列表</Button>} /></section>
  if (!detail) return <section className="devices">{back}{typeof problem === 'object' ? <ErrorState message={problem.message} onRetry={() => { setProblem(''); void load(false) }} /> : <Loading />}</section>

  const { box, unit, station } = detail, scrapped = box.state === 'SCRAPPED'
  // 报废的盒子上还有探头时要能取下来，别的都不能做
  const can = (action: DeviceAction) => (!scrapped || action === 'REMOVE_PROBE') && canDo(access, org, action)
  // 当场读、改地址、校准、升级、改设置都要塘的范围；没装的没有，停用的只能看
  const placed = box.installed && unit?.status === 'ACTIVE' && station.status !== 'INACTIVE'
  const close = () => setPanel(null)
  /** pending：登记好了，盒子还没收到新设置。 */
  const saved = (text: string, result?: Done) => {
    const replaced = typeof panel === 'object' && panel?.dialog === 'removeProbe' && panel.order?.resolution === 'REPLACED' && placed && can('ADD_PROBE') ? panel.probe : undefined
    // 换探头：旧的取下了，接着加新的；盒子还没收到新设置时先让人看到那句话
    if (replaced && !result?.pending) return openNewProbe(box.device_id, replaced)
    if (result?.written !== undefined) setWritten({ version: result.written, late: false })
    setPanel(null); setMessage({ text, pending: result?.pending, replaced, upgrade: result?.upgrade || typeof panel === 'object' && panel?.dialog === 'upgrade' }); void load(true)
  }
  const open = (dialog: BoxDialog | ProbeDialog, probe?: ProbeDetail, order?: WorkOrder) => { setMessage(null); setPanel({ dialog, probe, order }) }
  const readNow = (probe: string) => { setOpened(probe); setRead(old => ({ probe, serial: (old?.serial ?? 0) + 1 })) }
  const addProbe = () => openInstall('add-probe', { device_id: box.device_id })

  const act: Record<Exclude<NextAction, 'INSTALL'>, () => void> = {
    RESUME_INSTALL: () => openInstall('add-box', { station_id: station.station_id, unit_id: unit?.unit_id, device_id: box.device_id }),
    ADD_PROBE: addProbe, DIAGNOSE: () => setPanel('why'), REVIEW: () => { setMessage(null); setPanel('check') },
    READ_NOW: () => { if (box.next_device_id) readNow(box.next_device_id) },
    TROUBLESHOOT: () => openAccessCheck({ gateway_id: box.device_id, serial_no: box.serial_no }),
  }
  const next = box.next_action
  // 没装的盒子，“装到塘或地块”在位置那张卡片里
  const offered = next && next !== 'INSTALL' && can(next)
    && (next !== 'RESUME_INSTALL' || box.onboarding?.mine || box.onboarding?.restartable) && (next !== 'READ_NOW' || placed && box.next_device_id)
  const canAddProbe = placed && can('ADD_PROBE') && !['INSTALLING', 'NO_PROBE', 'ACCESS_STOPPED'].includes(box.state)
  const Dialog = typeof panel === 'object' && panel ? DIALOGS[panel.dialog] : null
  const canReport = box.can_report && can('REPORT')

  return <BoxPondProvider detail={detail} onRefresh={() => { void load(true) }}><section className="devices">
    {back}
    {/* 只看第一次读到的状态：对不上也清掉，免得以后重读时自己弹出来 */}
    {wanted && <Once run={() => { setWanted(''); if (offered && wanted === next) act[next as keyof typeof act]() }} />}
    <PageHeader className="box-head" title={box.name} description={<><Pill tone={stateTone(box.state)}>{box.state_label}</Pill>{box.last_contact_at && !scrapped && <span>最近联系 {when(box.last_contact_at)}</span>}</>}
      actions={canReport && <Button onClick={() => open('report')}>报修</Button>} />
    <Stopped onReload={() => { void load(true) }} />
    {message && <p role="status" className="box-notice" data-tone={message.pending ? 'warn' : undefined}>{message.text}{message.replaced && <Button size="sm" onClick={() => openNewProbe(box.device_id, message.replaced)}>加新探头</Button>}</p>}
    {problem === 'stale' && <p role="status" className="box-notice">最新内容没有读出来。<Button variant="text" size="sm" onClick={() => { void load(true) }}>重新读取</Button></p>}
    {(box.state_text || offered) && <div className="devices-say" data-tone={stateTone(box.state)}>
      <span>{[box.state_text, box.state === 'ACCESS_STOPPED' && !offered && '请联系平台'].filter(Boolean).join('，')}</span>
      {offered && <Button variant="primary" disabled={next === 'READ_NOW' && reading} onClick={act[next as keyof typeof act]}>{actionLabel[next]}</Button>}
    </div>}
    {!scrapped && detail.notices.map((notice, index) => <NoticeLine key={`${notice.code}:${notice.device_id ?? notice.order_id ?? index}`} client={client} org={org} gatewayId={box.gateway_id} notice={notice} can={can} onSaved={saved} onTroubleshoot={act.TROUBLESHOOT} onOpen={dialog => open(dialog,
      detail.probes.find(probe => probe.device_id === notice.device_id), detail.orders.find(order => order.order_id === notice.order_id))}
      ready={notice.action !== 'REMOVE_PROBE' || detail.probes.some(probe => probe.device_id === notice.device_id)} />)}
    <div className="box-columns">
      <div>
        <section className="box-card" aria-label="探头">
          <header><h2>探头</h2>{canAddProbe && <Button size="sm" onClick={addProbe}>加探头</Button>}</header>
          {detail.probes.length ? <ProbeRows detail={detail} can={can} placed={placed} opened={opened} onToggle={id => setOpened(old => old === id ? null : id)} read={read} reading={reading} onRead={readNow} onReading={setReading}
            onDialog={open} onSaved={saved} /> : <p className="box-empty">还没有探头</p>}
        </section>
        {cameraField && <CamerasBoundary><Suspense fallback={<CamerasShell><Loading compact /></CamerasShell>}>
          <BoxCameras client={client} company={org} unitId={cameraField} gatewayId={box.gateway_id} canEdit={!scrapped && box.state !== 'ACCESS_STOPPED' && station.status === 'ACTIVE' && access.farm.has('structure.unit.update')} />
        </Suspense></CamerasBoundary>}
        <BoxRecords detail={detail} onCheck={detail.scope === 'COMPANY' && can('REVIEW') ? act.REVIEW : undefined} />
      </div>
      <div><Side client={client} org={org} detail={detail} can={can} placed={placed} staff={isPlatformStaff(access)} allowUpgrade={allowUpgrade && placed} written={written} reread={reread} onDialog={open} onSaved={saved} /></div>
    </div>

    {panel === 'why' && <WhyDrawer detail={detail} reread={reread} onClose={close} onBack={() => { close(); setMessage({ text: '盒子联系上了' }) }} onReport={canReport ? () => open('report') : undefined} />}
    {panel === 'check' && <CheckInstall client={client} org={org} detail={detail} access={access} onClose={close} onChanged={() => { void load(true) }} />}
    {Dialog && typeof panel === 'object' && panel && <Dialog client={client} org={org} detail={detail} order={panel.order} onClose={close} onDone={saved}
      probe={panel.probe && (detail.probes.find(probe => probe.device_id === panel.probe!.device_id) ?? panel.probe)} />}
  </section></BoxPondProvider>
}

const CamerasShell = ({ children }: { children: ReactNode }) => <section className="box-card" aria-label="相机"><header><h2>相机</h2></header><div className="box-cameras-shell">{children}</div></section>

/** 相机卡片没下载下来或显示出错时只影响这张卡片。lazy 会记住下载失败，所以只能重新加载页面。 */
class CamerasBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() { return { failed: true } }
  render() {
    return this.state.failed ? <CamerasShell><ErrorState compact title="相机没有打开" onRetry={() => window.location.reload()} retryLabel="重新加载页面" /></CamerasShell> : this.props.children
  }
}

function Once({ run }: { run: () => void }) {
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(run, [])
  return null
}

function Side({ client, org, detail, can, placed, staff, allowUpgrade, written, reread, onDialog, onSaved }: {
  client: FarmClient; org: string; detail: BoxDetail; can: (action: DeviceAction) => boolean; placed: boolean; staff: boolean; allowUpgrade: boolean; written: Written | null
  reread: () => Promise<BoxDetail>; onDialog: (dialog: BoxDialog) => void; onSaved: (message: string, result?: Done) => void
}) {
  const upgrade = useUpgrade(detail, allowUpgrade)
  const common = { detail, can, onDialog }
  return <><BoxPlace {...common} /><BoxSettings {...common} client={client} org={org} upgrade={upgrade} placed={placed} written={written} onSaved={onSaved} /><BoxTechnical {...common} placed={placed} client={client} org={org} staff={staff && can('CONFIGURE')} upgrade={upgrade} reread={reread} onSaved={onSaved} /></>
}

/** 权限变了或没权限了：塘上下文停住，要重新读过才能接着用。 */
function Stopped({ onReload }: { onReload: () => void }) {
  return useBoxPondStopped() ? <p role="alert" className="box-notice">权限有变化，要重新读取才能接着用。<Button size="sm" onClick={onReload}>重新读取</Button></p> : null
}

const NOTICE_DIALOGS = { REMOVE_PROBE: 'removeProbe', REPLACE_BOX: 'replace', RETIRE_BOX: 'retire', CONTINUE_REPLACEMENT: 'replace' } as const
function NoticeLine({ client, org, gatewayId, notice, ready, can, onTroubleshoot, onOpen, onSaved }: {
  client: FarmClient; org: string; gatewayId: string; notice: Notice
  /** 要取下的探头还在这台盒子上。 */
  ready: boolean
  can: (action: DeviceAction) => boolean; onTroubleshoot: () => void; onOpen: (dialog: BoxDialog | ProbeDialog) => void; onSaved: (message: string, result?: Done) => void
}) {
  const { run, busy, uncertain, error } = useCommand<BoxChange>(key => devicesApi.resendSettings(client, org, gatewayId, key))
  const { action } = notice
  useUnsavedGuard(busy || uncertain)
  const click = async () => {
    if (action === 'TROUBLESHOOT') return onTroubleshoot()
    if (action !== 'RESEND') return onOpen(NOTICE_DIALOGS[action!])
    const result = await run()
    if (!result) return
    const left = result.boxes.filter(item => !item.saved)
    if (!left.length) return onSaved('设置已存好，盒子联网后会收到')
    const why = left.map(item => pendingText(item.pending_reason)).find(Boolean)
    // 回来的还有探头原来那台：只说没存上的那一台
    if (left.every(item => item.gateway_id !== gatewayId)) return onSaved(why ? `这台的设置已存好，探头原来的盒子还没存上：${why}` : '这台的设置已存好，探头原来的盒子还没存上，请到那台点“再发一次”', { pending: true })
    onSaved(why ? `设置还没存上：${why}` : '设置还没存上，请稍后再点“再发一次”', { pending: true })
  }
  return <div className="devices-say" data-tone="warn"><span>{notice.text}{error && <span role="alert" className="box-error">{error}</span>}</span>
    {action && ready && can(action) && <Button loading={busy} onClick={() => { void click() }}>{noticeActionLabel[action]}</Button>}</div>
}
