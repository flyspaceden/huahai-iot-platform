import { probeReferenceName } from './probeReference'
import {abbreviateIdentifier} from './identifierText'
import Identifier from './Identifier'
import { baseSampleTime, sampleInstant, useBaseBusinessTimezone } from './baseSampleTime'
import { uiError } from './uiError'
import { useAdminPond,useInstallationApi,usePondApi,pondAccessEnded,pondContextError } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { adminApi } from './api'
import { busName, emptyConfiguration, soleBus } from './busName'
import { AssetDialog } from './AssetWorkspace'
import ChannelHistory from './ChannelHistory'
import SensorAddressMaintenance from './SensorAddressMaintenance'
import SensorReadProbe from './SensorReadProbe'
import { adminPageHref } from './AdminSidebar'
import type { Gateway, ProtocolMetric, Station } from './types'
import './sensor-configuration.css'
import { Button, PageHeader, Table } from './design'

export type SensorOutput = { channel_key: string; metric_code: number; unit: string; block_id: string; register_offset: number; data_type: string; byte_order: string; scale: number; offset: number; reject_negative: boolean }
export type SensorTemplate = { template_id: string; version: number; source_ref: string; blocks: Array<{ block_id: string; function: number; start: number; count: number }>; outputs: SensorOutput[] }
type Channel = { channel_id: string; channel_key: string; binding_revision: number; enabled: boolean }
export type PhysicalSensor = { asset_id: string; point_id: string; bus_id: string; modbus_address: number; interval_seconds: number; enabled: boolean; template: SensorTemplate; channels: Channel[] }
export type CollectionConfig = { node_id: string; buses: Array<{ bus_id: string; baudrate: number; data_bits: number; parity: string; stop_bits: number }>; devices: PhysicalSensor[] }
/** bus_ids：这台盒子有哪几路 485（按型号，服务端给）；旧后端没有。 */
export type Snapshot = { bus_ids?: string[]; desired_revision: number; reported_revision: number | null; sync_status: string; payload: string | null; node_id: string; binding_current: boolean }
export type Point = { point_id: string; name: string; unit_id?:string }
export type PublishedModel = { organization_id: string; model_name: string; template: SensorTemplate }
export type Reading = { source_type?: string; channel_id: string; point_id: string; asset_id: string; value: number; unit: string; observed_at_ms: number; quality: string; calibration_state: string; config_revision: number; binding_revision: number }
export type RuntimeStatus = { app_version: string | null; queue_pending: number | null; clock_valid: boolean | null; reported_at: string | null; channels: Array<{ channel_id: string; status: string; error_code?: string; reported_at?: string }> }
type Edit = { configuration: CollectionConfig; revision: number; device?: PhysicalSensor; initialAddress?: number; initialPointId?: string; initialBusId?: string }
type InstallationPreview = { target: CollectionConfig; added: string[]; changed: string[]; removed: string[] }
const isProbeAddition = (plan: InstallationPreview, asset: string) => plan.added.length === 1 && plan.added[0] === asset && !plan.changed.length && !plan.removed.length
export type InstallationCheckpoint = { assetId: string; requestKey: string; revision: number; pointId: string; newPoint: string; busId: string; address: number; interval: number; enabled: boolean; selected: string[]; preview: InstallationPreview | null }
const key = () => crypto.randomUUID()
const templateKey = (template: SensorTemplate) => `${template.template_id}:${template.version}`
const statusText: Record<string, string> = { NOT_CONFIGURED: '尚未配置', WAITING_DEVICE: '等待设备同步', OFFERED: '已发送配置', APPLIED: '设备已生效', FAILED: '同步失败', APPLIED_WITH_WARNINGS: '已生效，部分采集异常' }
export const readStatusText: Record<string, string> = { OK: '最近读取正常', TIMEOUT: '读取超时', READ_ERROR: '读取异常', DISABLED: '设备已停用' }
export const calibrationStatusText: Record<string, string> = { AUTO_CHECKED: '自动检查通过', UNVERIFIED: '未登记人工校准', VERIFIED: '已核验', VALID: '有效', EXPIRED: '已过期', REJECTED: '未通过', UNKNOWN: '待核对' }
const readingQualityText: Record<string, string> = { GOOD: '质量标记良好', SUSPECT: '数据存疑', BAD: '质量异常', MISSING: '观测缺失', UNKNOWN: '质量待核验' }
export function usableConfiguration(value: unknown): value is CollectionConfig {
  if (!value || typeof value !== 'object') return false
  const config = value as CollectionConfig
  if (typeof config.node_id !== 'string' || !Array.isArray(config.buses) || !config.buses.length || !Array.isArray(config.devices)) return false
  if (!config.buses.every(bus => bus && typeof bus.bus_id === 'string' && typeof bus.parity === 'string' && [bus.baudrate, bus.data_bits, bus.stop_bits].every(Number.isInteger))) return false
  return config.devices.every(device => device && ['asset_id','point_id','bus_id'].every(field => typeof device[field as keyof PhysicalSensor] === 'string') && Number.isInteger(device.modbus_address) && Number.isInteger(device.interval_seconds) && typeof device.enabled === 'boolean' && Array.isArray(device.channels)
    && device.channels.every(channel => channel && typeof channel.channel_id === 'string' && typeof channel.channel_key === 'string' && Number.isInteger(channel.binding_revision) && typeof channel.enabled === 'boolean')
    && device.template && typeof device.template.template_id === 'string' && Number.isInteger(device.template.version) && Array.isArray(device.template.blocks) && device.template.blocks.length > 0 && Array.isArray(device.template.outputs)
    && device.template.outputs.every(output => output && typeof output.channel_key === 'string' && typeof output.unit === 'string' && Number.isInteger(output.metric_code)))
}
const errorText = (error: unknown, unitType?: string | null) => {
  if(error&&typeof error==='object'&&'reasonCode'in error&&/POND|COLLECTION_TARGET/.test(String(error.reasonCode)))return pondContextError(error, unitType)
  const code = error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : ''
  if (code === 'CONFIG_METRIC_STATION_MISMATCH') return '已启用指标不适用于当前基地类别。请核对基地类别，或停用不匹配的通道后重新检查；本次未发布，不会修改正在采集的配置。'
  if (code === 'CONFIG_METRIC_UNAVAILABLE') return '已启用指标尚未获准入库。请先核对指标登记状态；本次未发布，不会修改正在采集的配置。'
  if (code === 'CONFIG_METRIC_UNIT_MISMATCH') return '模板单位与登记指标不一致。请在型号模板中审核单位与换算后，再发布新版本；本次采集配置未发布。'
  if (code === 'DEVICE_PROFILE_NOT_VERIFIED') return '这台盒子尚未完成首次通用程序安装与能力登记；原采集不受影响。登记后即可在后台新增传感器。'
  if (code === 'MODBUS_ADDRESS_CONFLICT') return '同一总线上的地址已被占用。请先核对新探头的实际地址，后台不会自动改写探头地址。'
  if (/CAPACITY_EXCEEDED|BUS_COUNT_UNSUPPORTED/.test(code)) return '配置超过这台盒子已验证的容量或通信预算，请减少通道、延长周期或使用另一台盒子。'
  if (/VERSION|CONFLICT/.test(code)) return '配置已被修改，请刷新后重新核对；本次没有覆盖新配置。'
  if (/DISABLED|UNAVAILABLE|NOT_FOUND/.test(code)) return '采集配置服务或已发布模板尚未就绪，请稍后刷新。'
  return uiError(error, '操作未完成，请核对配置或重试。')
}

export default function SensorConfigurationWorkspace(props:Parameters<typeof SensorConfigurationWorkspaceContent>[0]) { const pond=useAdminPond();if(adminApi.mode==='api'&&(!pond?.unit||!pond.isCurrent()||pond.unit.station_id!==props.station?.id||pond.unit.organization_id!==props.station?.organizationId))return <p className="boundary-note">请先选择塘口</p>;return <SensorConfigurationWorkspaceContent key={pond?.scopeKey??props.station?.id??'none'} {...props}/> }
function SensorConfigurationWorkspaceContent({ station, gateways, roles, metrics = [], preferredTemplateKey = '' }: { station?: Pick<Station, 'id' | 'code' | 'name' | 'organizationId'>; gateways: Gateway[]; roles: string[]; metrics?: ProtocolMetric[]; preferredTemplateKey?: string }) {
  const pondApi=usePondApi()
  const choices = gateways.filter(g => g.id && g.stationCode === station?.code)
  const [gatewayId, setGatewayId] = useState('')
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null)
  const [models, setModels] = useState<PublishedModel[]>([])
  const [points, setPoints] = useState<Point[]>([])
  const [readings, setReadings] = useState<Reading[]>([])
  const [runtime, setRuntime] = useState<RuntimeStatus | null>(null)
  const [editing, setEditing] = useState<Edit | null>(null)
  const [busEditing, setBusEditing] = useState<Edit | null>(null)
  const [history, setHistory] = useState<{ channelId?: string } | null>(null)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [monitoringUnavailable, setMonitoringUnavailable] = useState(false)
  const [monitoringPending, setMonitoringPending] = useState(false)
  const [detailsReady, setDetailsReady] = useState(false)
  const [detailsLoading, setDetailsLoading] = useState(false)
  const [refresh, setRefresh] = useState(0)
  const [maintenanceOpen, setMaintenanceOpen] = useState(false)
  const generation = useRef(0)
  const gateway = choices.find(g => g.id === gatewayId)
  const onboardingModel = models.find(model => templateKey(model.template) === preferredTemplateKey)
  const businessTimezone = useBaseBusinessTimezone()
  const permission = usePermissionCheck()
  const canReadSamples = permission('/gateways/object/channel-telemetry', 'GET', true)
  const canReadRuntime = permission('/gateways/object/runtime-status', 'GET', true)
  const canEdit = adminApi.mode === 'api' && pondApi.context?.canWrite===true && permission('/gateways/object/configuration', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  const canAdd = canEdit || (pondApi.context?.canWrite && permission('/sensor-initializations', 'POST', false))
  const addHref = (address?: number, busId?: string) => {
    const url = new URL(adminPageHref('sensor-templates', station?.id, pondApi.context?.unit?.unit_id), window.location.origin)
    if (gatewayId) url.searchParams.set('gateway_id', gatewayId)
    if (preferredTemplateKey) url.searchParams.set('template', preferredTemplateKey)
    if (address !== undefined) url.searchParams.set('address', String(address))
    if (busId) url.searchParams.set('bus_id', busId)
    return url.pathname + url.search
  }
  useEffect(() => { generation.current++; setGatewayId(''); setSnapshot(null); setEditing(null); setBusEditing(null); setHistory(null); setMaintenanceOpen(false); setNotice(''); setError('') }, [station?.id])
  useEffect(() => {
    const current = ++generation.current
    setSnapshot(null); setReadings([]); setRuntime(null); setError(''); setMonitoringUnavailable(false); setMonitoringPending(false); setDetailsReady(false); setDetailsLoading(false)
    const controller = new AbortController()
    if (!gatewayId || !gateway || !station?.id || !station.organizationId || !pondApi.context?.isCurrent() || adminApi.mode !== 'api') return () => controller.abort()
    const organizationId = station.organizationId
    let active = true, busy = false
    const load = async () => {
      if (!active || controller.signal.aborted || busy || document.visibilityState === 'hidden' || !pondApi.context?.isCurrent()) return
      busy = true
      try {
        const valid = () => active && !controller.signal.aborted && generation.current === current && !!pondApi.context?.isCurrent()
        setError(''); setDetailsReady(false); setDetailsLoading(true); setMonitoringPending(canReadSamples || canReadRuntime)
        const state = pondApi.read<Snapshot>(`/gateways/${encodeURIComponent(gatewayId)}/configuration`,controller.signal).then(async value => {
          if (!valid()) return
          setSnapshot(value)
          const [samples, status] = await Promise.allSettled([
            canReadSamples ? pondApi.read<Reading[]>(`/gateways/${encodeURIComponent(gatewayId)}/channel-telemetry?limit=200&latest_only=true`,controller.signal) : null,
            canReadRuntime ? pondApi.read<RuntimeStatus>(`/gateways/${encodeURIComponent(gatewayId)}/runtime-status`,controller.signal) : null,
          ])
          if (!valid()) return
          setReadings(samples.status === 'fulfilled' && samples.value ? samples.value : [])
          setRuntime(status.status === 'fulfilled' ? status.value : null)
          setMonitoringUnavailable(samples.status === 'rejected' || status.status === 'rejected'); setMonitoringPending(false)
        }).catch(reason => {
          if (valid()) { setMonitoringPending(false); setError(errorText(reason, pondApi.context?.unit?.unit_type)); if (pondAccessEnded(reason)) { setSnapshot(null); setReadings([]); setRuntime(null); setPoints([]); setEditing(null); setBusEditing(null); setHistory(null); setMaintenanceOpen(false) } }
        })
        const details = Promise.all([
          adminApi.read<{ published: PublishedModel[] }>(`/sensor-model-templates?organization_id=${encodeURIComponent(organizationId)}&summary=true`,controller.signal),
          pondApi.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`,controller.signal),
        ]).then(([catalog, positions]) => {
          if (valid()) { setModels(catalog.published.filter(m => m.organization_id === organizationId)); setPoints(positions); setDetailsReady(true) }
        }).catch(reason => {
          if (valid()) { setDetailsReady(false); setError(errorText(reason, pondApi.context?.unit?.unit_type)) }
        }).finally(() => { if (valid()) setDetailsLoading(false) })
        await Promise.all([state, details])
      } catch (reason) { if (active && !controller.signal.aborted && generation.current === current && pondApi.context?.isCurrent()) {setError(errorText(reason, pondApi.context?.unit?.unit_type));if(pondAccessEnded(reason)){setSnapshot(null);setReadings([]);setRuntime(null);setPoints([]);setEditing(null);setBusEditing(null);setHistory(null);setMaintenanceOpen(false)}} }
      finally { busy = false }
    }
    void load()
    const timer = window.setInterval(() => { void load() }, 30000)
    const resume = () => { if (document.visibilityState !== 'hidden') void load() }
    document.addEventListener('visibilitychange',resume)
    return () => { active = false; controller.abort(); clearInterval(timer); document.removeEventListener('visibilitychange',resume) }
  }, [gatewayId, gateway?.id, station?.id, station?.organizationId, refresh, canReadSamples, canReadRuntime, pondApi.context?.scope])
  let configuration: CollectionConfig | null = null
  if (snapshot) {
    try {
      if (snapshot.payload) {
        const { schema: _schema, revision: _revision, ...value } = JSON.parse(snapshot.payload)
        if (usableConfiguration(value)) configuration = value
      } else configuration = emptyConfiguration(snapshot.node_id, snapshot.bus_ids)
    } catch { /* Never replace unreadable saved configuration with an empty target. */ }
  }
  const pointName = (id: string) => points.find(p => p.point_id === id)?.name ?? (detailsLoading ? '测点资料读取中…' : id)
  const latest = new Map<string, Reading>()
  const editGeneration = generation.current
  for (const row of readings) if (!latest.has(row.channel_id)) latest.set(row.channel_id, row)
  return <section className="page-section collection-workspace">
    <PageHeader title="传感器采集配置" actions={<><Button onClick={() => setRefresh(v => v + 1)}>刷新配置状态</Button>{canAdd && <a className="ds-btn ds-btn--primary onboarding-screen-link" href={addHref()}><span className="ds-btn__label">{preferredTemplateKey ? '接入刚发布的型号' : '新增传感器'}</span></a>}</>} />
    {preferredTemplateKey && <p role="status" className="boundary-note">已从型号审核进入配置步骤。{onboardingModel ? `型号：${onboardingModel.model_name}（v${onboardingModel.template.version}）。` : '请选择盒子以载入刚发布的型号。'}选择盒子、测点和实际地址，保存后继续核对设备回执与真实入库；发布模板本身不会启动采集。</p>}
    <label className="collection-gateway">采集盒子<select value={gatewayId} onChange={e => { setGatewayId(e.target.value); setSnapshot(null); setEditing(null); setBusEditing(null); setHistory(null); setMaintenanceOpen(false); setNotice('') }}><option value="">请选择当前塘口的盒子</option>{choices.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label>
    {adminApi.mode !== 'api' && <p className="boundary-note">演示模式不下发采集配置。请使用在线管理模式。</p>}
    {error && <p role="alert" className="form-error">{error}</p>}{notice && <p role="status" className="success-copy">{notice}</p>}
    {snapshot && <>{monitoringUnavailable && <p role="status">读数或运行回报暂未读取，仍可核对采集配置。</p>}<div className="collection-state"><div><span>后台目标版本</span><strong>{snapshot.desired_revision || '未配置'}</strong></div><div><span>设备实际版本</span><strong>{snapshot.reported_revision ?? '尚未回报'}</strong></div><div><span>同步状态</span><strong>{statusText[snapshot.sync_status] ?? '等待状态确认'}</strong></div></div>
      {!snapshot.binding_current && <p role="alert">盒子归属已变化，须完成迁移后再修改采集配置。</p>}
      {!configuration && <p role="alert">保存的配置无法读取。请联系管理员，不会以空配置覆盖。</p>}
      <p className="boundary-note">{runtime?.reported_at ? `运行回报：${baseSampleTime(runtime.reported_at,businessTimezone)}；应用 ${runtime.app_version}；待入库队列 ${runtime.queue_pending} 条；${runtime.clock_valid ? '设备时钟有效' : '设备时钟待校准，不上传正式采样'}。` : !canReadRuntime ? '当前账号无权查看设备运行回报。' : monitoringUnavailable ? '设备运行回报暂未读取。' : monitoringPending ? '正在读取设备运行回报…' : '尚未收到设备运行回报。'}运行回报与配置生效、数据入库是不同状态。</p>
      <div className="onboarding-actions"><Button disabled={!canEdit || !configuration || !snapshot.binding_current} onClick={() => configuration && setBusEditing({ configuration, revision: snapshot.desired_revision })}>设置总线通信参数</Button>
      <Button onClick={() => setHistory({})}>查看通道历史</Button></div>
      <div className="collection-heading"><h2>已配置传感器与测点</h2></div>
      <Table caption="采集配置" rows={configuration?.devices ?? []} rowKey="asset_id" emptyText="暂无采集配置" columns={[
{ key: 'c0', title: '测点 / 型号', minWidth: 200, render: device => <>{pointName(device.point_id)}<small className="asset-code">{models.find(m => templateKey(m.template) === templateKey(device.template))?.model_name ?? (detailsLoading ? '型号资料读取中…' : device.template.template_id)} · 版本{device.template.version}</small></> },
{ key: 'c1', title: '总线 / 地址', minWidth: 140, render: device => <><Identifier value={busName(device.bus_id, configuration!.buses.length)}/> / {device.modbus_address}</> },
{ key: 'c2', title: '采样周期', minWidth: 120, render: device => <>{device.enabled ? `${device.interval_seconds} 秒` : '目标已停用'}</> },
{ key: 'c3', title: '指标与最近入库', minWidth: 320, render: device => <>{device.channels.map(channel => { const reading = latest.get(channel.channel_id); const state = runtime?.channels?.find(c => c.channel_id === channel.channel_id); const code = device.template.outputs.find(o => o.channel_key === channel.channel_key)?.metric_code; const oldBinding = reading && (reading.binding_revision !== channel.binding_revision || reading.point_id !== device.point_id); return <div key={channel.channel_id}>{probeReferenceName(code, reading?.source_type ?? 'DEVICE') ?? metrics.find(m => Number(m.code) === code)?.name ?? `指标 ${code}`}：{reading ? `${reading.value} ${reading.unit}` : !canReadSamples ? '无权查看读数' : monitoringUnavailable ? '读数待核对' : monitoringPending ? '正在读取当前读数…' : '尚未入库'}{reading && <small className="asset-code"><time dateTime={sampleInstant(reading.observed_at_ms)} title={sampleInstant(reading.observed_at_ms)}>{baseSampleTime(reading.observed_at_ms, businessTimezone)}</time> · {reading.calibration_state === 'AUTO_CHECKED' ? '自动检查通过' : reading.calibration_state === 'UNVERIFIED' ? '待核验' : Object.hasOwn(readingQualityText, reading.quality) ? readingQualityText[reading.quality] : '质量待核验'} · 采样配置版本{reading.config_revision}</small>}{oldBinding && <small className="form-error">旧绑定采样（{pointName(reading.point_id)}），不是当前目标绑定的新读数。</small>}<small className="asset-code">{state ? (readStatusText[state.status] ?? '状态待核对') : monitoringPending ? '正在读取运行状态…' : '尚未回报读取状态'}{state?.reported_at && ` · ${baseSampleTime(state.reported_at,businessTimezone)}`}</small></div> })}</> },
{ key: 'c4', title: '操作', minWidth: 140, render: device => <><Button disabled={!canEdit || !detailsReady || !snapshot.binding_current} onClick={() => configuration && setEditing({ configuration, revision: snapshot.desired_revision, device })}>编辑此探头</Button></> }
]} />
      {configuration?.devices.length === 0 && <p>还没有通用采集配置。旧版盒子的固定程序不在这里自动迁移，首次安装通用程序前原采集保持不变。</p>}
      {canEdit && configuration && <details className="collection-hardware-maintenance" open={maintenanceOpen} onToggle={event => setMaintenanceOpen(event.currentTarget.open)}>
        <summary><span><strong>修改探头硬件地址</strong><small>仅在地址重复或需要更改探头地址时使用</small></span><span className="maintenance-disclosure">{maintenanceOpen ? '收起工具' : '展开改地址工具'}</span></summary>
        {maintenanceOpen && <SensorAddressMaintenance gatewayId={gatewayId} configuration={configuration} ready={snapshot.binding_current && snapshot.sync_status === 'APPLIED' && snapshot.reported_revision === snapshot.desired_revision} onApplied={(address, busId) => window.location.assign(addHref(address, busId))} />}
      </details>}
    </>}
    {editing && gateway && station?.id && <CollectionEditor edit={editing} gatewayId={gatewayId} stationId={station.id} models={models} points={points} metrics={metrics} preferredTemplateKey={preferredTemplateKey} onClose={() => setEditing(null)} onSaved={() => { if (generation.current !== editGeneration) return; setEditing(null); setNotice('目标配置已保存，等待盒子同步。请核对设备实际版本和新采样时间。'); setRefresh(v => v + 1) }} />}
    {busEditing && <BusEditor edit={busEditing} gatewayId={gatewayId} onClose={() => setBusEditing(null)} onSaved={() => { if (generation.current !== editGeneration) return; setBusEditing(null); setNotice('总线目标参数已保存，等待设备同步；不会自动修改探头内部通信参数。'); setRefresh(v => v + 1) }} />}
    {history && gateway && <ChannelHistory timeZone={businessTimezone} gatewayId={gatewayId} channelId={history.channelId} metrics={metrics} pointName={pointName} onClose={() => setHistory(null)} />}
  </section>
}

export function changeBus(configuration: CollectionConfig, busId: string, baudrate: number, parity: string, stopBits: number): CollectionConfig {
  const before = configuration.buses.find(b => b.bus_id === busId)
  if (!before) throw new Error('unknown bus')
  if (before.baudrate === baudrate && before.parity === parity && before.stop_bits === stopBits) return configuration
  return { ...configuration, buses: configuration.buses.map(b => b.bus_id === busId ? { ...b, baudrate, parity, stop_bits: stopBits } : b), devices: configuration.devices.map(d => d.bus_id === busId ? { ...d, channels: d.channels.map(c => ({ ...c, binding_revision: c.binding_revision + 1 })) } : d) }
}

function BusEditor({ edit, gatewayId, onClose, onSaved }: { edit: Edit; gatewayId: string; onClose: () => void; onSaved: () => void }) {
  const pondApi=usePondApi()
  const { buses } = edit.configuration
  const [busId, setBusId] = useState(soleBus(edit.configuration))
  const [baudrate, setBaudrate] = useState(buses[0].baudrate)
  const [parity, setParity] = useState(buses[0].parity)
  const [stopBits, setStopBits] = useState(buses[0].stop_bits)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const nonce = useRef(key())
  const lock = useRef(false)
  const save = async () => {
    if (lock.current || !confirmed || !busId) return
    lock.current = true; setBusy(true); setError('')
    const changed = changeBus(edit.configuration, busId, baudrate, parity, stopBits)
    const body = { desired: { node_id: changed.node_id, buses: changed.buses, devices: changed.devices }, expected_revision: edit.revision }
    try { await pondApi.mutate(`/gateways/${gatewayId}/configuration/preview`, 'POST', body, { idempotencyKey: nonce.current + '-preview' }); await pondApi.mutate(`/gateways/${gatewayId}/configuration`, 'POST', body, { idempotencyKey: nonce.current }); onSaved() }
    catch (reason) { setError(errorText(reason, pondApi.context?.unit?.unit_type)) } finally { lock.current = false; setBusy(false) }
  }
  return <AssetDialog title="总线通信参数" onClose={() => { if (!busy) onClose() }}><p className="boundary-note">同一总线上的所有探头必须使用相同通信参数。这里只改网关，不会改传感器内部参数。</p>
    <fieldset className="collection-fields" disabled={busy} onChange={() => { nonce.current = key(); setError('') }}>
      {buses.length > 1 && <label>选择总线<select value={busId} onChange={e => { const bus = buses.find(b => b.bus_id === e.target.value); setBusId(bus?.bus_id ?? ''); if (bus) { setBaudrate(bus.baudrate); setParity(bus.parity); setStopBits(bus.stop_bits) } setConfirmed(false) }}><option value="">请选择</option>{buses.map(b => <option key={b.bus_id} value={b.bus_id}>{abbreviateIdentifier(busName(b.bus_id, buses.length))}</option>)}</select></label>}
      {busId && <>
      <label>波特率<select value={baudrate} onChange={e => { setBaudrate(Number(e.target.value)); setConfirmed(false) }}>{[1200,2400,4800,9600,19200,38400,57600,115200].map(v => <option key={v}>{v}</option>)}</select></label>
      <label>校验位<select value={parity} onChange={e => { setParity(e.target.value); setConfirmed(false) }}><option value="N">无校验</option><option value="E">偶校验</option><option value="O">奇校验</option></select></label>
      <label>停止位<select value={stopBits} onChange={e => { setStopBits(Number(e.target.value)); setConfirmed(false) }}><option>1</option><option>2</option></select></label>
      <label className="confirm-line"><input type="checkbox" checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />已核对这条总线上所有探头的实际参数。</label></>}
    </fieldset>{error && <p role="alert" className="form-error">{error}</p>}<Button variant="primary" disabled={busy || !confirmed || !busId} onClick={() => { void save() }}>保存总线配置</Button></AssetDialog>
}

function InlineInstallation({ children }: { children: ReactNode; title: string; onClose: () => void }) { return <div className="onboarding-installation">{children}</div> }

export function CollectionEditor({ edit, gatewayId, stationId, models, points, metrics, preferredTemplateKey, onClose, onSaved, inline = false, checkpoint, onCheckpoint, fixedContext = false, probeGateway, onRefresh }: { edit: Edit; gatewayId: string; stationId: string; models: PublishedModel[]; points: Point[]; metrics: ProtocolMetric[]; preferredTemplateKey: string; onClose: () => void; onSaved: (assetId: string) => void; inline?: boolean; checkpoint?: InstallationCheckpoint; onCheckpoint?: (value: InstallationCheckpoint) => void; fixedContext?: boolean; probeGateway?: Gateway; onRefresh?: () => void }) {
  const pondApi=useInstallationApi(), unitType=useAdminPond()?.unit?.unit_type
  const original = edit.device
  const addOnly = inline && fixedContext && !original
  const preferred = models.find(model => templateKey(model.template) === preferredTemplateKey)
  const [modelKey, setModelKey] = useState(original ? templateKey(original.template) : preferred ? preferredTemplateKey : '')
  const [pointId, setPointId] = useState(checkpoint?.pointId ?? original?.point_id ?? edit.initialPointId ?? '')
  const [newPoint, setNewPoint] = useState(checkpoint?.newPoint ?? '')
  const [createdPoints, setCreatedPoints] = useState<Point[]>([])
  const [address, setAddress] = useState(checkpoint?.address ?? original?.modbus_address ?? edit.initialAddress ?? 1)
  const [interval, setInterval] = useState(checkpoint?.interval ?? original?.interval_seconds ?? 30)
  const [enabled, setEnabled] = useState(checkpoint?.enabled ?? original?.enabled ?? true)
  const [selected, setSelected] = useState<string[]>(checkpoint?.selected ?? original?.channels.filter(c => c.enabled).map(c => c.channel_key) ?? preferred?.template.outputs.map(o => o.channel_key) ?? [])
  const [busId, setBusId] = useState(checkpoint?.busId ?? original?.bus_id ?? edit.initialBusId ?? soleBus(edit.configuration))
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [preview, setPreview] = useState<InstallationPreview | null>(checkpoint?.preview ?? null)
  const stableAsset = useRef(checkpoint?.assetId ?? original?.asset_id ?? key())
  const requestKey = useRef(checkpoint?.requestKey ?? key())
  const baseRevision = useRef(checkpoint?.preview ? checkpoint.revision : edit.revision)
  const lock = useRef(false)
  const active = useRef(true)
  useEffect(() => { active.current = true; return () => { active.current = false } }, [])
  const template = models.find(m => templateKey(m.template) === modelKey)?.template ?? (original && templateKey(original.template) === modelKey ? original.template : undefined)
  const invalidated = () => { setPreview(null); setError(''); requestKey.current = key() }
  const checkpointCallback = useRef(onCheckpoint)
  checkpointCallback.current = onCheckpoint
  const remember = (plan: InstallationPreview | null) => checkpointCallback.current?.({ assetId: stableAsset.current, requestKey: requestKey.current, revision: baseRevision.current, pointId, newPoint, busId, address, interval, enabled, selected, preview: plan })
  useEffect(() => { remember(preview) }, [pointId, newPoint, busId, address, interval, enabled, selected, preview])
  const createPoint = async () => {
    if (lock.current || !newPoint.trim()) return
    lock.current = true; setBusy(true); setError('')
    try {
      const created = await pondApi.mutate<Point>('/measurement-points', 'POST', { station_id: stationId, name: newPoint.trim() }, { idempotencyKey: requestKey.current + '-point' })
      setCreatedPoints(current => current.some(point => point.point_id === created.point_id) ? current : [...current, created]); setPointId(created.point_id); invalidated()
    } catch (reason) { setError(errorText(reason, unitType)) } finally { lock.current = false; setBusy(false) }
  }
  const submit = async (publish: boolean) => {
    if (lock.current || !template || (publish ? !preview && !addOnly : !!preview)) return
    lock.current = true; setBusy(true); setError('')
    let writing = false
    try {
      let plan = preview
      if (!plan) {
        const mappingChanged = !!original && (original.point_id !== pointId || original.modbus_address !== address || original.bus_id !== busId || templateKey(original.template) !== templateKey(template))
        const channels = template.outputs.map(output => {
          const prior = original?.channels.find(c => c.channel_key === output.channel_key && original.template.outputs.find(o => o.channel_key === c.channel_key)?.metric_code === output.metric_code)
          return { channel_id: prior?.channel_id ?? key(), channel_key: output.channel_key, binding_revision: prior ? prior.binding_revision + (mappingChanged ? 1 : 0) : 1, enabled: selected.includes(output.channel_key) }
        })
        const device: PhysicalSensor = { asset_id: stableAsset.current, point_id: pointId, bus_id: busId, modbus_address: address, interval_seconds: interval, enabled, template, channels }
        const devices = original ? edit.configuration.devices.map(d => d.asset_id === original.asset_id ? device : d) : [...edit.configuration.devices, device]
        const target = { node_id: edit.configuration.node_id, buses: edit.configuration.buses, devices }
        baseRevision.current = edit.revision
        const diff = await pondApi.mutate<Omit<InstallationPreview, 'target'>>(`/gateways/${gatewayId}/configuration/preview`, 'POST', { desired: target, expected_revision: baseRevision.current }, { idempotencyKey: requestKey.current + '-preview' })
        if (!active.current) return
        plan = { target, added: diff.added, changed: diff.changed, removed: diff.removed }
        if (addOnly && !isProbeAddition(plan, stableAsset.current)) throw new Error('本次配置涉及已有探头，请刷新配置后核对。')
        setPreview(plan)
      }
      if (addOnly && !isProbeAddition(plan, stableAsset.current)) { setPreview(null); throw new Error('本次配置涉及已有探头，请刷新配置后核对。') }
      if (publish) {
        if (addOnly) remember(plan)
        writing = true
        await pondApi.mutate(`/gateways/${gatewayId}/configuration`, 'POST', { desired: plan.target, expected_revision: baseRevision.current }, { idempotencyKey: requestKey.current })
        if (active.current) onSaved(stableAsset.current)
      }
    } catch (reason) {
      if (!active.current) return
      const code = reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
      const status = reason && typeof reason === 'object' && 'status' in reason ? Number(reason.status) : 0
      const rejected = (status >= 400 && status < 500 && status !== 408 && code !== 'IDEMPOTENCY_CONFLICT') || code === 'CONFIG_VERSION_CONFLICT' || code.startsWith('CONFIG_METRIC_')
      if (addOnly && writing && rejected) { setPreview(null); requestKey.current = key() }
      setError(errorText(reason, unitType) + (writing && !rejected ? '请核对本次保存结果。' : ''))
    }
    finally { lock.current = false; if (active.current) setBusy(false) }
  }
  const Wrapper = inline ? InlineInstallation : AssetDialog
  const addressConflict = enabled && edit.configuration.devices.some(d => d.enabled && d.asset_id !== original?.asset_id && d.bus_id === busId && d.modbus_address === address)
  const blocker = !template ? '先选择已发布型号。' : !pointId || pointId === 'new' || (fixedContext && !points.some(p => p.point_id === pointId)) ? '先选择安装测点，或填写名称并创建测点档案。' : !busId ? '请选择接在哪一路。' : !edit.configuration.buses.some(b => b.bus_id === busId) ? '总线配置已变化，请重新核对安装信息。' : !selected.length ? '至少选择一个采集指标。' : !Number.isInteger(address) || address < 1 || address > 247 ? '填写 1–247 的实际通信地址。' : addressConflict ? '该总线地址已被另一只探头配置占用；请核对实际地址，必要时使用单探头改地址工具。' : !Number.isInteger(interval) || interval < 10 || interval > 86400 ? '采样周期应为 10–86400 秒。' : ''
  const sampling = <><label>采样周期（秒）<input type="number" min={10} max={86400} value={interval} onChange={e => setInterval(Number(e.target.value))} /></label>
    <label className="confirm-line"><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)} />启用采集</label>
    <fieldset><legend>采集指标</legend>{template?.outputs.map(output => <label key={output.channel_key} className="confirm-line"><input type="checkbox" checked={selected.includes(output.channel_key)} onChange={e => setSelected(current => e.target.checked ? [...current, output.channel_key] : current.filter(v => v !== output.channel_key))} />{metrics.find(m => Number(m.code) === output.metric_code)?.name ?? `指标 ${output.metric_code}`}（{output.unit}）</label>)}</fieldset></>
  const block = template?.blocks.find(b => b.count <= 16 && template.outputs.some(o => o.block_id === b.block_id && selected.includes(o.channel_key)))
  return <Wrapper title={original ? '编辑采集配置' : '新增实体传感器'} onClose={() => { if (!busy) onClose() }}>
    {!addOnly && <p className="boundary-note">这里设置盒子读取的地址。改写探头硬件地址请使用维护工具。</p>}
    <fieldset disabled={busy || addOnly && !!preview} className="collection-fields" onChange={invalidated}>
      {!fixedContext && <><label>已发布型号<select value={modelKey} onChange={e => { if (!original && modelKey) setBusId(soleBus(edit.configuration)); setModelKey(e.target.value); setSelected(models.find(m => templateKey(m.template) === e.target.value)?.template.outputs.map(o => o.channel_key) ?? []) }}><option value="">请选择型号</option>{models.map(m => <option key={templateKey(m.template)} value={templateKey(m.template)}>{m.model_name} · v{m.template.version}</option>)}</select></label>
      <label>安装测点<select value={pointId} onChange={e => setPointId(e.target.value)}><option value="">请选择测点</option>{[...points, ...createdPoints.filter(p => !points.some(old => old.point_id === p.point_id))].map(p => <option key={p.point_id} value={p.point_id}>{p.name}</option>)}{original && !points.some(p => p.point_id === original.point_id) && <option value={original.point_id}>原测点（{abbreviateIdentifier(String(original.point_id??'—'))}）</option>}<option value="new">新建测点</option></select></label></>}
      {pointId === 'new' && <><label>新测点名称<input maxLength={120} value={newPoint} onChange={e => setNewPoint(e.target.value)} placeholder="例如：一号棚东侧" /></label><p className="help">测点是独立档案，创建后可以重复使用；不会开始采集。</p><Button type="button" disabled={busy || !newPoint.trim()} onClick={() => { void createPoint() }}>创建测点档案</Button></>}
      {!fixedContext && <>{edit.configuration.buses.length > 1 && <label>接在哪一路<select value={busId} onChange={e => setBusId(e.target.value)}><option value="">请选择</option>{edit.configuration.buses.map(bus => <option key={bus.bus_id} value={bus.bus_id}>{abbreviateIdentifier(busName(bus.bus_id, edit.configuration.buses.length))}</option>)}</select></label>}
      <label>传感器实际地址<input type="number" min={1} max={247} value={address} onChange={e => setAddress(Number(e.target.value))} /></label></>}
      {addOnly ? <details className="onboarding-advanced"><summary>采样设置　{interval} 秒 · {selected.length} 项指标</summary><div className="collection-fields">{sampling}</div></details> : sampling}
    </fieldset>
    {addOnly && !preview && probeGateway && block && template && <SensorReadProbe block={block} gateways={[probeGateway]} candidate={template} metrics={metrics} connection={{ gatewayId, busId, address }} disabledReason={busy ? '正在保存采集配置。' : addressConflict ? '该地址已用于另一只探头。' : undefined} onStart={() => { void submit(true) }} startDisabled={busy || !!blocker} />}
    {error && <div role="alert" className="form-error">{error}{addOnly && !preview && onRefresh && <Button variant="text" onClick={onRefresh}>刷新配置</Button>}</div>}
    {preview && !addOnly && <div className="boundary-note"><strong>变更核对</strong><p>新增 {preview.added.length} 台，修改 {preview.changed.length} 台，移除 {preview.removed.length} 台。</p><p>目标基于版本 {edit.revision}。</p></div>}
    {blocker && !(addOnly && preview) && <p className="help" role="status">{blocker}</p>}
    <div className="mutation-footer onboarding-actions">
      <Button disabled={busy || addOnly && !!preview} onClick={onClose}>{addOnly ? '返回安装资料' : '取消'}</Button>
      {!addOnly && <Button disabled={busy || !!blocker || !!preview} onClick={() => { void submit(false) }}>检查变更</Button>}
      <Button variant="primary" disabled={busy || (!addOnly && !preview) || !!blocker && !(addOnly && preview)} onClick={() => { void submit(true) }}>{busy ? '正在保存…' : addOnly ? preview ? '核对本次保存' : '开始接入' : '保存并同步'}</Button>
    </div>
  </Wrapper>
}
