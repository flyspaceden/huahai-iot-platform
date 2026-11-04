import { useAdminPond,usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { adminApi } from './api'
import { AssetWorkspace } from './AssetWorkspace'
import { CollectionEditor, usableConfiguration } from './SensorConfigurationWorkspace'
import type { CollectionConfig, PhysicalSensor, Point, PublishedModel, Reading, RuntimeStatus, Snapshot } from './SensorConfigurationWorkspace'
import type { AdminSnapshot, Gateway, Station } from './types'
import './sensor-inventory.css'

type Pack = { gateway: Gateway; snapshot: Snapshot; config: CollectionConfig; readings: Reading[]; runtime: RuntimeStatus }
type View = 'current' | 'inactive' | 'legacy'
const stamp = (ms: number) => new Date(ms).toLocaleString()
const syncLabels: Record<string, string> = { APPLIED: '设备已生效', APPLIED_WITH_WARNINGS: '已生效，部分采集异常', WAITING_DEVICE: '等待设备同步', OFFERED: '等待设备确认', FAILED: '同步失败', NOT_CONFIGURED: '尚未配置' }
const readLabels: Record<string, string> = { OK: '最近读取正常', TIMEOUT: '读取超时', READ_ERROR: '读取异常', DISABLED: '设备已停用' }

export function currentSensorReading(pack: Pack, device: PhysicalSensor, channel: PhysicalSensor['channels'][number], historical = false) {
  return pack.readings.filter(r => r.channel_id === channel.channel_id && r.asset_id === device.asset_id && r.point_id === device.point_id && r.binding_revision === channel.binding_revision && (r.config_revision === pack.snapshot.reported_revision || historical && pack.snapshot.reported_revision !== null && r.config_revision <= pack.snapshot.reported_revision))
    .sort((a, b) => b.observed_at_ms - a.observed_at_ms)[0]
}

export default function SensorInventoryWorkspace(props:Parameters<typeof SensorInventoryWorkspaceContent>[0]) { const pond=useAdminPond();if(adminApi.mode==='api'&&!pond?.unit)return <p className="boundary-note">请先选择塘口</p>;return <SensorInventoryWorkspaceContent key={pond?.scopeKey??props.station?.id??'none'} {...props}/> }
function SensorInventoryWorkspaceContent({ station, data, roles, onRefresh, legacyMaintenance, onAdd }: {
  station?: Station; data: AdminSnapshot; roles: string[]; onRefresh: () => void; legacyMaintenance?: (key: string) => ReactNode; onAdd?: () => void;
}) {
  const pondApi=usePondApi()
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
  const [refresh, setRefresh] = useState(0)
  const [notice, setNotice] = useState('')
  const [editing, setEditing] = useState<{ pack: Pack; device?: PhysicalSensor } | null>(null)
  const generation = useRef(0)
  const permission = usePermissionCheck()
  const canAdd=adminApi.mode==='api'&&pondApi.context?.canWrite===true&&permission('/sensor-initializations','POST',false)
  const canReadConfiguration=permission('/gateways/object/configuration','GET',true)
  const canEdit = adminApi.mode === 'api' && pondApi.context?.canWrite===true && permission('/gateways/object/configuration', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  useEffect(() => { setPacks([]); setPoints([]); setModels([]); setView('current'); setQuery(''); setGatewayFilter(''); setEditing(null); setNotice('') }, [station?.id, scope])
  useEffect(() => {
    const current = ++generation.current
    let active = true, busy = false
    setLoading(true); setErrors([])
    if (!station?.id || adminApi.mode !== 'api' || !canReadConfiguration) { setPacks([]); setLoading(false); return }
    const load = async () => {
      if (busy) return
      busy = true
      try {
        const [catalog, positions, results] = await Promise.all([
          adminApi.read<{ published: PublishedModel[] }>('/sensor-model-templates'),
          pondApi.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`),
          Promise.allSettled(choices.map(async gateway => {
            const path = `/gateways/${encodeURIComponent(gateway.id!)}`
            const [snapshot, readings, runtime] = await Promise.all([
              pondApi.read<Snapshot>(`${path}/configuration`),
              pondApi.read<Reading[]>(`${path}/channel-telemetry?limit=200`),
              pondApi.read<RuntimeStatus>(`${path}/runtime-status`),
            ])
            if (!snapshot.binding_current) throw new Error('gateway binding changed')
            const config = snapshot.payload ? JSON.parse(snapshot.payload) : { node_id: snapshot.node_id, buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
            if (!usableConfiguration(config)) throw new Error('invalid configuration')
            return { gateway, snapshot, config, readings, runtime } as Pack
          })),
        ])
        if (!active || generation.current !== current) return
        setModels(catalog.published.filter(m => m.organization_id === station.organizationId)); setPoints(positions)
        setPacks(results.flatMap(r => r.status === 'fulfilled' ? [r.value] : []))
        setErrors(results.flatMap((r, i) => r.status === 'rejected' ? [`${choices[i].name || choices[i].code}：采集档案暂时无法读取，请刷新重试。`] : []))
      } catch { if (active && generation.current === current) { setPacks([]); setErrors(['传感器档案暂时无法读取，请刷新重试。']) } }
      finally { busy = false; if (active && generation.current === current) setLoading(false) }
    }
    void load()
    const timer = window.setInterval(() => { void load() }, 30000)
    return () => { active = false; clearInterval(timer) }
  }, [station?.id, scope, refresh, canReadConfiguration])
  const pointName = (id: string) => points.find(p => p.point_id === id)?.name ?? '测点名称待补充'
  const modelName = (device: PhysicalSensor) => models.find(m => m.template.template_id === device.template.template_id && m.template.version === device.template.version)?.model_name ?? '型号名称待补充'
  const enabled = (device: PhysicalSensor) => device.enabled && device.channels.some(c => c.enabled)
  const entries = packs.flatMap(pack => pack.config.devices.map(device => ({ pack, device })))
  const visible = entries.filter(({ pack, device }) => (view === 'current' ? enabled(device) : !enabled(device)) && (!gatewayFilter || pack.gateway.id === gatewayFilter) && `${pointName(device.point_id)} ${modelName(device)} ${pack.gateway.code} ${device.modbus_address}`.toLowerCase().includes(query.toLowerCase()))
  const selectedPack = packs.find(p => p.gateway.id === gatewayFilter) ?? (packs.length === 1 ? packs[0] : undefined)
  const editGeneration = generation.current
  if(!canReadConfiguration)return <section className="page-section sensor-inventory"><header className="page-title"><h1>传感器</h1>{canAdd&&onAdd&&<button className="primary" onClick={onAdd}>新增传感器</button>}</header><p className="boundary-note">当前账号无权查看现有探头</p></section>
  return <section className="page-section sensor-inventory">
    <header className="page-title"><div><h1>传感器</h1><p>按实体探头管理。一个探头的多个指标显示在同一条档案内，读数每 30 秒刷新。</p></div><button className="secondary" onClick={() => setRefresh(v => v + 1)}>刷新传感器</button></header>
    <div className="inventory-tabs" role="tablist" aria-label="传感器档案范围">{([['current', '当前探头'], ['inactive', '停用探头'], ['legacy', '旧版档案']] as const).map(([value, label]) => <button key={value} role="tab" aria-selected={view === value} onClick={() => { setView(value); setEditing(null) }}>{label}</button>)}</div>
    {view === 'legacy' ? <><p className="boundary-note">此处显示历史读数。{pondApi.context && <button type="button" className="text-button" onClick={() => setView('current')}>打开当前塘采集配置</button>}</p><AssetWorkspace kind="sensors" data={data} currentStationCode={station?.code} roles={roles} onRefresh={onRefresh} maintenance={legacyMaintenance} historical /></> : <>
      <div className="asset-toolbar"><label>搜索探头<input value={query} placeholder="测点、型号、网关或地址" onChange={e => setQuery(e.target.value)} /></label><label>采集网关<select value={gatewayFilter} onChange={e => { setGatewayFilter(e.target.value); setEditing(null) }}><option value="">当前基地全部网关</option>{choices.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label><span>{loading ? '正在读取…' : `${visible.length} 只${view === 'current' ? '当前' : '停用'}探头`}</span>{(canEdit||canAdd&&!!onAdd) && <button className="primary" disabled={!onAdd && (!canEdit||!selectedPack || !selectedPack.snapshot.binding_current || !models.length)} onClick={() => onAdd ? onAdd() : canEdit&&selectedPack && setEditing({ pack: selectedPack })}>新增传感器</button>}</div>
      {canEdit && packs.length > 1 && !gatewayFilter && <p className="boundary-note">新增传感器时，请先选择它连接的采集网关。</p>}
      {errors.map(message => <p role="alert" key={message} className="form-error">{message}</p>)}{notice && <p role="status" className="success-copy">{notice}</p>}
      <div className="table-frame"><table><thead><tr><th>测点 / 型号</th><th>网关 / 通信地址</th><th>采集状态</th><th>指标与最新读数</th><th>操作</th></tr></thead><tbody>{visible.map(({ pack, device }) => <tr key={`${pack.gateway.id}:${device.asset_id}`}>
        <td>{pointName(device.point_id)}<small className="asset-code">{modelName(device)} · 型号版本 {device.template.version}</small></td>
        <td>{pack.gateway.name || pack.gateway.code}<small className="asset-code">{device.bus_id} · 地址 {device.modbus_address}</small></td>
        <td>{enabled(device) ? `目标采样周期 ${device.interval_seconds} 秒` : '已停用'}<small className="asset-code">{syncLabels[pack.snapshot.sync_status] ?? '同步状态待核对'} · 目标 {pack.snapshot.desired_revision} / 实际 {pack.snapshot.reported_revision ?? '未回报'}</small></td>
        <td>{device.channels.filter(c => view === 'inactive' || c.enabled).map(channel => {
          const output = device.template.outputs.find(o => o.channel_key === channel.channel_key)
          const reading = currentSensorReading(pack, device, channel, view === 'inactive')
          const runtime = pack.runtime?.channels?.find(c => c.channel_id === channel.channel_id)
          const stale = reading && Date.now() - reading.observed_at_ms > Math.max(90000, device.interval_seconds * 3000)
          return <div className="inventory-reading" key={channel.channel_id}><strong>{data.protocolMetrics.find(m => Number(m.code) === output?.metric_code)?.name ?? `指标 ${output?.metric_code}`}：{reading ? `${reading.value} ${reading.unit}` : '尚无当前绑定读数'}</strong>{reading && <small>{view === 'inactive' ? '最后采样' : '采样时间'}：{stamp(reading.observed_at_ms)}{stale ? ' · 较早读数' : ''} · {reading.quality === 'SUSPECT' ? '质量存疑' : reading.quality === 'GOOD' ? '质量合格' : '质量待核验'}</small>}<small>{runtime ? readLabels[runtime.status] ?? '读取状态待核对' : '尚未回报读取状态'}{runtime?.reported_at ? ` · ${new Date(runtime.reported_at).toLocaleString()}` : ''}</small></div>
        })}</td><td><button className="secondary" disabled={!canEdit || !pack.snapshot.binding_current} onClick={() => setEditing({ pack, device })}>编辑采集配置</button></td>
      </tr>)}</tbody></table></div>
      {!loading && !visible.length && !errors.length && <p className="boundary-note">当前范围没有{view === 'current' ? '启用的' : '停用的'}探头。{view === 'current' ? '可选择已发布型号新增传感器；旧版设备请查看旧版档案。' : '已淘汰探头的旧档案可在“旧版档案”查看。'}</p>}
    </>}
    {editing && station?.id && <CollectionEditor key={`${editing.pack.gateway.id}:${editing.device?.asset_id ?? 'new'}`} edit={{ configuration: editing.pack.config, revision: editing.pack.snapshot.desired_revision, device: editing.device }} gatewayId={editing.pack.gateway.id!} stationId={station.id} models={models} points={points} metrics={data.protocolMetrics} preferredTemplateKey="" onClose={() => setEditing(null)} onSaved={() => { if (generation.current !== editGeneration) return; setEditing(null); setNotice('采集配置已保存。等待设备同步后核对实际版本与新采样时间。'); setRefresh(v => v + 1) }} />}
  </section>
}
