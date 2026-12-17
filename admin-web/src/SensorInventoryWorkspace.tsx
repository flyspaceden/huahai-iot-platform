import Identifier from './Identifier'
import { baseSampleTime, sampleInstant, useBaseBusinessTimezone } from './baseSampleTime'
import { useAdminPond,usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { adminApi } from './api'
import { AssetWorkspace } from './AssetWorkspace'
import { ChannelCalibrationDialog, channelCalibrationStates, type CalibrationTarget } from './ChannelCalibrationDialog'
import { busName, emptyConfiguration } from './busName'
import { CollectionEditor } from './SensorConfigurationWorkspace'
import { usableConfiguration } from './collectionConfig'
import type { CollectionConfig, PhysicalSensor, Point, PublishedModel, Reading, RuntimeStatus, Snapshot } from './collectionConfig'
import type { AdminSnapshot, Gateway, Station } from './types'
import './sensor-inventory.css'
import { Button, PageHeader, Select, Table, Tabs, TextField, Toolbar, } from './design'

type CalibrationState = { channel_id: string; state: string; due_at: string | null }
type Pack = { calibrations?: CalibrationState[] | null; gateway: Gateway; snapshot: Snapshot; config: CollectionConfig; readings: Reading[]; runtime: RuntimeStatus | null; monitoringPending?: boolean; monitoringUnavailable?: boolean }
type View = 'current' | 'inactive' | 'legacy'
const syncLabels: Record<string, string> = { APPLIED: '设备已生效', APPLIED_WITH_WARNINGS: '已生效，部分采集异常', WAITING_DEVICE: '等待设备同步', OFFERED: '等待设备确认', FAILED: '同步失败', NOT_CONFIGURED: '尚未配置' }
const readLabels: Record<string, string> = { OK: '最近读取正常', TIMEOUT: '读取超时', READ_ERROR: '读取异常', DISABLED: '设备已停用' }

export function currentSensorReading(pack: Pack, device: PhysicalSensor, channel: PhysicalSensor['channels'][number], historical = false) {
  return pack.readings.filter(r => r.channel_id === channel.channel_id && r.asset_id === device.asset_id && r.point_id === device.point_id && r.binding_revision === channel.binding_revision && (r.config_revision === pack.snapshot.reported_revision || historical && pack.snapshot.reported_revision !== null && r.config_revision <= pack.snapshot.reported_revision))
    .sort((a, b) => b.observed_at_ms - a.observed_at_ms)[0]
}

export default function SensorInventoryWorkspace(props:Parameters<typeof SensorInventoryWorkspaceContent>[0]) { const pond=useAdminPond();if(adminApi.mode==='api'&&(!pond?.unit||!pond.isCurrent()||pond.unit.station_id!==props.station?.id||pond.unit.organization_id!==props.station?.organizationId))return <p className="boundary-note">请先选择塘口</p>;return <SensorInventoryWorkspaceContent key={pond?.scopeKey??props.station?.id??'none'} {...props}/> }
function SensorInventoryWorkspaceContent({ station, data, roles, onRefresh, legacyMaintenance, onAdd, legacyLoading=false, legacyError='', onLegacyViewChange }: {
  station?: Station; data: AdminSnapshot; roles: string[]; onRefresh: () => void; legacyMaintenance?: (key: string) => ReactNode; onAdd?: (gatewayId?: string) => void; legacyLoading?: boolean; legacyError?: string; onLegacyViewChange?: (show: boolean) => void;
}) {
  const pondApi=usePondApi()
  const businessTimezone = useBaseBusinessTimezone()
  const choices = data.gateways.filter(g => g.id && g.stationCode === station?.code)
  const scope = choices.map(g => g.id).sort().join(',')
  const [view, setView] = useState<View>('current')
  const [query, setQuery] = useState('')
  const [gatewayFilter, setGatewayFilter] = useState('')
  const [packs, setPacks] = useState<Pack[]>([])
  const [models, setModels] = useState<PublishedModel[]>([])
  const [points, setPoints] = useState<Point[]>([])
  const [errors, setErrors] = useState<string[]>([])
  const [loading, setLoading] = useState(true)
  const [detailsReady, setDetailsReady] = useState(false)
  const [detailsLoading, setDetailsLoading] = useState(true)
  const [refresh, setRefresh] = useState(0)
  const [notice, setNotice] = useState('')
  const [calibration, setCalibration] = useState<CalibrationTarget | null>(null)
  const [editing, setEditing] = useState<{ pack: Pack; device?: PhysicalSensor } | null>(null)
  const generation = useRef(0)
  const permission = usePermissionCheck()
  const canAdd=adminApi.mode==='api'&&pondApi.context?.canWrite===true&&permission('/sensor-initializations','POST',false)
  const canReadCalibration = permission('/gateways/object/channel-calibrations', 'GET', true)
  const canReadConfiguration=permission('/gateways/object/configuration','GET',true)
  const canEdit = adminApi.mode === 'api' && pondApi.context?.canWrite===true && permission('/gateways/object/configuration', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  useEffect(() => { setPacks([]); setPoints([]); setModels([]); setQuery(''); setGatewayFilter(''); setEditing(null); setNotice('') }, [station?.id, scope])
  useEffect(() => {
    const current = ++generation.current
    let active = true, busy = false
    const controller = new AbortController()
    setLoading(true); setErrors([]); setDetailsReady(false); setDetailsLoading(true)
    if (!station?.id || !station.organizationId || adminApi.mode !== 'api' || !pondApi.context?.unit || !pondApi.context.isCurrent() || !canReadConfiguration || !choices.length) { setPacks([]); setPoints([]); setModels([]); setLoading(Boolean(canReadConfiguration&&pondApi.context?.gatewaysLoading)); if(canReadConfiguration&&pondApi.context?.gatewaysError)setErrors(['盒子目录暂未读取，请重新读取塘口。']); return () => controller.abort() }
    const organizationId = station.organizationId
    const load = async () => {
      if (!active || controller.signal.aborted || busy || document.visibilityState === 'hidden' || !pondApi.context?.isCurrent()) return
      busy = true
      try {
        const valid = () => active && !controller.signal.aborted && generation.current === current && !!pondApi.context?.isCurrent()
        setErrors([]); setDetailsReady(false); setDetailsLoading(true)
        const configurations = Promise.allSettled(choices.map(async gateway => {
          const snapshot = await pondApi.read<Snapshot>(`/gateways/${encodeURIComponent(gateway.id!)}/configuration`,controller.signal)
          if (!snapshot.binding_current) throw new Error('gateway binding changed')
          const config = snapshot.payload ? JSON.parse(snapshot.payload) : emptyConfiguration(snapshot.node_id, snapshot.bus_ids)
          if (!usableConfiguration(config)) throw new Error('invalid configuration')
          const pack: Pack = { gateway, snapshot, config, readings: [], runtime: null, calibrations: null, monitoringPending: true }
          if (valid()) setPacks(previous => [...previous.filter(item => item.gateway.id !== gateway.id), { ...pack, readings: previous.find(item => item.gateway.id === gateway.id)?.readings ?? [] }])
          return pack
        }))
        const details = Promise.all([
          adminApi.read<{ published: PublishedModel[] }>(`/sensor-model-templates?organization_id=${encodeURIComponent(organizationId)}&summary=true`,controller.signal),
          pondApi.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`,controller.signal),
        ]).then(([catalog, positions]) => {
          if (valid()) { setModels(catalog.published.filter(m => m.organization_id === organizationId)); setPoints(positions); setDetailsReady(true) }
        }).catch(() => {
          if (valid()) { setDetailsReady(false); setErrors(previous => [...previous,'测点或型号资料暂时无法读取，编辑暂不可用，请刷新重试。']) }
        }).finally(() => { if (valid()) setDetailsLoading(false) })
        const results = await configurations
        if (!valid()) return
        setPacks(previous => previous.filter(pack => results.some(result => result.status === 'fulfilled' && result.value.gateway.id === pack.gateway.id)))
        setLoading(false)
        setErrors(previous => [...previous, ...results.flatMap((result, i) => result.status === 'rejected' ? [`${choices[i].name || choices[i].code}：采集档案暂时无法读取，请刷新重试。`] : [])])
        await Promise.all([details, ...results.flatMap(result => result.status === 'fulfilled' ? [result.value] : []).map(async pack => {
          const path = `/gateways/${encodeURIComponent(pack.gateway.id!)}`
          const [samples, status, calibrations] = await Promise.allSettled([
            pondApi.read<Reading[]>(`${path}/channel-telemetry?limit=200&latest_only=true`,controller.signal),
            pondApi.read<RuntimeStatus>(`${path}/runtime-status`,controller.signal),
            canReadCalibration ? pondApi.read<CalibrationState[]>(`${path}/channel-calibrations`,controller.signal) : Promise.resolve(null),
          ])
          if (!valid()) return
          const unavailable = samples.status === 'rejected' || status.status === 'rejected' || calibrations.status === 'rejected'
          setPacks(previous => previous.map(item => item.snapshot === pack.snapshot ? { ...pack,
            readings: samples.status === 'fulfilled' ? samples.value : [], runtime: status.status === 'fulfilled' ? status.value : null,
            calibrations: calibrations.status === 'fulfilled' && Array.isArray(calibrations.value) ? calibrations.value : null,
            monitoringPending: false, monitoringUnavailable: unavailable } : item))
          if (unavailable) setErrors(previous => [...previous,`${pack.gateway.name || pack.gateway.code}：部分读数、运行或校准状态暂未读取，请刷新重试。`])
        })])
      } catch { if (active && !controller.signal.aborted && generation.current === current && pondApi.context?.isCurrent()) { setPacks([]); setErrors(['传感器档案暂时无法读取，请刷新重试。']) } }
      finally { busy = false; if (active && !controller.signal.aborted && generation.current === current && pondApi.context?.isCurrent()) setLoading(false) }
    }
    void load()
    const timer = window.setInterval(() => { void load() }, 30000)
    const resume = () => { if (document.visibilityState !== 'hidden') void load() }
    document.addEventListener('visibilitychange',resume)
    return () => { active = false; controller.abort(); clearInterval(timer); document.removeEventListener('visibilitychange',resume) }
  }, [station?.id, station?.organizationId, scope, refresh, canReadConfiguration, canReadCalibration, pondApi.context?.scope, !scope&&pondApi.context?.gatewaysLoading, !scope&&pondApi.context?.gatewaysError])
  const pointName = (id: string) => points.find(p => p.point_id === id)?.name ?? (detailsLoading ? '测点资料读取中…' : '测点名称待补充')
  const modelName = (device: PhysicalSensor) => models.find(m => m.template.template_id === device.template.template_id && m.template.version === device.template.version)?.model_name ?? (detailsLoading ? '型号资料读取中…' : '型号名称待补充')
  const enabled = (device: PhysicalSensor) => device.enabled && device.channels.some(c => c.enabled)
  const entries = packs.flatMap(pack => pack.config.devices.map(device => ({ pack, device })))
  const visible = entries.filter(({ pack, device }) => (view === 'current' ? enabled(device) : !enabled(device)) && (!gatewayFilter || pack.gateway.id === gatewayFilter) && `${pointName(device.point_id)} ${modelName(device)} ${pack.gateway.code} ${device.modbus_address}`.toLowerCase().includes(query.toLowerCase()))
  const selectedPack = packs.find(p => p.gateway.id === gatewayFilter) ?? (packs.length === 1 ? packs[0] : undefined)
  const editGeneration = generation.current
  if(!canReadConfiguration)return <section className="page-section sensor-inventory"><PageHeader title="传感器" actions={canAdd&&onAdd&&<Button variant="primary" onClick={() => onAdd()}>新增传感器</Button>} /><p className="boundary-note">当前账号无权查看现有探头</p></section>
  return <section className="page-section sensor-inventory">
    <PageHeader title="传感器" actions={<><Button onClick={() => view==='legacy' ? onRefresh() : setRefresh(v => v + 1)}>刷新传感器</Button>{view !== 'legacy' && (canEdit || canAdd && !!onAdd) && <Button variant="primary" disabled={!onAdd && (!canEdit || !selectedPack || !selectedPack.snapshot.binding_current || !detailsReady || !models.length)} onClick={() => onAdd ? onAdd(gatewayFilter || undefined) : canEdit && selectedPack && setEditing({ pack: selectedPack })}>新增传感器</Button>}</>} />
    <Tabs label="传感器档案范围" className="inventory-tabs" value={view} items={[{ key: 'current', label: '当前探头' }, { key: 'inactive', label: '停用探头' }, { key: 'legacy', label: '旧版档案' }]} onChange={value => { const next = value as View; setView(next); if(view!==next)onLegacyViewChange?.(next==='legacy'); setEditing(null) }} />
    {view === 'legacy' ? <><p className="boundary-note">此处显示历史读数。{pondApi.context && <Button variant="text" onClick={() => {setView('current');onLegacyViewChange?.(false)}}>打开当前塘采集配置</Button>}</p>{legacyLoading ? <p role="status">正在读取旧版档案…</p> : legacyError ? <p role="alert" className="form-error">{legacyError}<Button variant="text" onClick={onRefresh}>重试</Button></p> : <AssetWorkspace kind="sensors" data={data} currentStationCode={station?.code} roles={roles} onRefresh={onRefresh} maintenance={legacyMaintenance} historical />}</> : <>
      <Toolbar end={<span className="asset-count">{loading ? '正在读取…' : `${visible.length} 只${view === 'current' ? '当前' : '停用'}探头`}</span>}><TextField label="搜索探头" value={query} placeholder="测点、型号、网关或地址" onChange={e => setQuery(e.target.value)} /><Select label="采集网关" value={gatewayFilter} onChange={e => { setGatewayFilter(e.target.value); setEditing(null) }} placeholder="当前基地全部网关" options={choices.map(g => ({ value: g.id!, label: g.name || g.code }))} /></Toolbar>
      {errors.map(message => <p role="alert" key={message} className="form-error">{message}</p>)}{notice && <p role="status" className="success-copy">{notice}</p>}
      <Table caption="传感器列表" rows={visible} rowKey={({ pack, device }) => `${pack.gateway.id}:${device.asset_id}`} state={loading && !visible.length ? 'loading' : undefined} emptyText="暂无探头" columns={[
{ key: 'point', title: '测点 / 型号', minWidth: 200, render: ({ device }) => <>{pointName(device.point_id)}<small className="asset-code">{modelName(device)} · 型号版本 {device.template.version}</small></> },
{ key: 'gw', title: '网关 / 通信地址', minWidth: 200, render: ({ pack, device }) => <>{pack.gateway.name || pack.gateway.code}<small className="asset-code"><Identifier value={busName(device.bus_id, pack.config.buses.length)}/> · 地址 {device.modbus_address}</small></> },
{ key: 'state', title: '采集状态', minWidth: 200, render: ({ pack, device }) => <>{enabled(device) ? `目标采样周期 ${device.interval_seconds} 秒` : '已停用'}<small className="asset-code">{syncLabels[pack.snapshot.sync_status] ?? '同步状态待核对'} · 目标 {pack.snapshot.desired_revision} / 实际 {pack.snapshot.reported_revision ?? '未回报'}</small></> },
{ key: 'read', title: '指标与最新读数', minWidth: 320, render: ({ pack, device }) => <>{device.channels.filter(c => view === 'inactive' || c.enabled).map(channel => {
          const output = device.template.outputs.find(o => o.channel_key === channel.channel_key)
          const reading = currentSensorReading(pack, device, channel, view === 'inactive')
          const calibration = pack.calibrations?.find(item => item.channel_id === channel.channel_id)
          const runtime = pack.runtime?.channels?.find(c => c.channel_id === channel.channel_id)
          const stale = reading && Date.now() - reading.observed_at_ms > Math.max(90000, device.interval_seconds * 3000)
          return <div className="inventory-reading" key={channel.channel_id}><strong>{data.protocolMetrics.find(m => Number(m.code) === output?.metric_code)?.name ?? `指标 ${output?.metric_code}`}：{reading ? `${reading.value} ${reading.unit}` : pack.monitoringPending ? '正在读取当前读数…' : pack.monitoringUnavailable ? '当前读数待核对' : '尚无当前绑定读数'}</strong>{reading && <small>{view === 'inactive' ? '最后采样' : '采样时间'}：<time dateTime={sampleInstant(reading.observed_at_ms)} title={sampleInstant(reading.observed_at_ms)}>{baseSampleTime(reading.observed_at_ms, businessTimezone)}</time>{stale ? ' · 较早读数' : ''} · {reading.quality === 'SUSPECT' ? '质量存疑' : reading.quality === 'GOOD' ? (reading.calibration_state === 'AUTO_CHECKED' ? '自动检查通过' : '质量合格') : '质量待核验'}</small>}<small>{runtime ? readLabels[runtime.status] ?? '读取状态待核对' : pack.monitoringPending ? '正在读取运行状态…' : pack.monitoringUnavailable ? '运行状态待核对' : '尚未回报读取状态'}{runtime?.reported_at ? ` · ${baseSampleTime(runtime.reported_at,businessTimezone)}` : ''}</small><div className="page-actions"><span>{reading?.calibration_state === 'AUTO_CHECKED' ? '自动检查通过' : calibration ? channelCalibrationStates[calibration.state] || '校准状态待核对' : pack.monitoringPending ? '正在读取校准状态…' : '校准状态待核对'}{calibration?.due_at && ' · 至' + new Date(calibration.due_at).toLocaleDateString('zh-CN')}</span>{permission('/gateways/object/channel-calibrations/channel', 'GET', true) || permission('/gateways/object/channel-calibrations/channel', 'POST', false) ? <Button variant="text" onClick={() => setCalibration({gatewayId:pack.gateway.id!,channelId:channel.channel_id,title:(pointName(device.point_id) + ' · ' + (data.protocolMetrics.find(m => Number(m.code) === output?.metric_code)?.name ?? '检测指标'))})}>校准记录</Button> : null}</div></div>
        })}</> },
{ key: 'ops', title: '操作', minWidth: 150, render: ({ pack, device }) => <><Button disabled={!canEdit || !detailsReady || !pack.snapshot.binding_current} onClick={() => setEditing({ pack, device })}>编辑采集配置</Button></> }
]} />
      {!loading && !visible.length && !errors.length && <p className="boundary-note">{query.trim()?'未找到匹配的探头，请调整搜索。':<>当前范围没有{view === 'current' ? '启用的' : '停用的'}探头。{view === 'current' ? '可选择已发布型号新增传感器；旧版设备请查看旧版档案。' : '已淘汰探头的旧档案可在“旧版档案”查看。'}</>}</p>}
    </>}
    {calibration && <ChannelCalibrationDialog key={calibration.gatewayId + ':' + calibration.channelId} target={calibration} canWrite={pondApi.context?.canWrite===true && permission('/gateways/object/channel-calibrations/channel', 'POST', roles.some(role => ['PLATFORM_SUPER_ADMIN','ORG_ADMIN'].includes(role)))} onClose={() => setCalibration(null)} onSaved={() => setRefresh(value => value + 1)} />}
    {editing && station?.id && <CollectionEditor key={`${editing.pack.gateway.id}:${editing.device?.asset_id ?? 'new'}`} edit={{ configuration: editing.pack.config, revision: editing.pack.snapshot.desired_revision, device: editing.device }} gatewayId={editing.pack.gateway.id!} stationId={station.id} models={models} points={points} metrics={data.protocolMetrics} preferredTemplateKey="" onClose={() => setEditing(null)} onSaved={() => { if (generation.current !== editGeneration) return; setEditing(null); setNotice('采集配置已保存。等待设备同步后核对实际版本与新采样时间。'); setRefresh(v => v + 1) }} />}
  </section>
}
