import { useEffect, useRef, useState } from 'react'
import { useAdminPond, useInstallationApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import SensorInitialOnboarding from './SensorInitialOnboarding'
import { adminApi } from './api'
import type { Gateway, ProtocolMetric, Station } from './types'
import SensorTemplateWorkspace, { TemplateEditor, type Catalog, type Draft, type Published } from './SensorTemplateWorkspace'
import SensorDocumentUploader from './SensorDocumentUploader'
import { CollectionEditor, usableConfiguration, type CollectionConfig, type Point, type Reading, type RuntimeStatus, type Snapshot, type PhysicalSensor } from './SensorConfigurationWorkspace'
import { emptyTask, restoreTask, storeTask, type OnboardingTask } from './sensorOnboardingTask'
import './sensor-onboarding.css'

const modelKey = (model: Published) => `${model.template.template_id}:${model.template.version}`
const steps = ['选择安装位置', '识别与核对型号', '启动采集，看新数据']
type Pack = { snapshot: Snapshot; config: CollectionConfig; points: Point[]; readings: Reading[]; runtime: RuntimeStatus }
const number = (value: number) => Number(value.toPrecision(6)).toLocaleString(undefined, { maximumFractionDigits: 6 })
const noRuntime: RuntimeStatus = { app_version: null, queue_pending: null, clock_valid: null, reported_at: null, channels: [] }

// Saved desired config, old readings and an old binding are never success.
export function onboardingReading(pack: Pack, device: PhysicalSensor, channel: PhysicalSensor['channels'][number], now = Date.now()) {
  if (!pack.snapshot.binding_current || pack.snapshot.reported_revision !== pack.snapshot.desired_revision || !['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)) return undefined
  return pack.readings.filter(r => r.channel_id === channel.channel_id && r.asset_id === device.asset_id && r.point_id === device.point_id && r.binding_revision === channel.binding_revision && r.config_revision === pack.snapshot.desired_revision && Number.isFinite(r.value) && r.observed_at_ms <= now + 30000 && now - r.observed_at_ms <= Math.max(90000, device.interval_seconds * 3000)).sort((a, b) => b.observed_at_ms - a.observed_at_ms)[0]
}

type Props = { station?: Station; gateways: Gateway[]; metrics: ProtocolMetric[]; roles: string[]; accountId?: string; onInventory?: () => void }
export default function SensorOnboardingWorkspace(props: Props) {
  const pond=useAdminPond(), permission=usePermissionCheck()
  const legacy=props.roles.some(role=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(role))
  const full=permission('/gateways/object/configuration','POST',legacy), create=permission('/sensors','POST',legacy), initial=permission('/sensor-initializations','POST',false)
  const requested=new URLSearchParams(window.location.search).get('initial')==='true'
  if (pond && (requested || create&&!full)) return initial
    ? <SensorInitialOnboarding key={pond.scopeKey} station={props.station} gateways={props.gateways} onInventory={props.onInventory}/>
    : <p className="boundary-note">当前账号无法使用新探头首次接入服务</p>
  return <TaskWorkspace key={`${props.accountId}:${props.roles.join('|')}:${props.station?.organizationId}:${props.station?.id}:${pond?.scopeKey ?? ''}`} {...props} />
}

function TaskWorkspace({ station, gateways, metrics, roles, accountId, onInventory }: Props) {
  const api=useInstallationApi(), pond=useAdminPond(), permission=usePermissionCheck()
  const legacy=roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r))
  const canConfigure=adminApi.mode==='api' && (!pond || pond.canWrite) && permission('/gateways/object/configuration','POST',legacy)
  const canReadSamples=permission('/gateways/object/channel-telemetry','GET',true)
  const canReadRuntime=permission('/gateways/object/runtime-status','GET',true)
  const canEdit=canConfigure && permission('/sensor-model-templates/drafts','POST',legacy)
  const choices = gateways.filter(g => g.id && g.stationCode === station?.code)
  const storageKey = canConfigure && accountId && station?.id && station.organizationId ? `hh-sensor-task:v1:${accountId}:${station.organizationId}:${station.id}${pond?.unit ? ':' + pond.unit.unit_id : ''}` : undefined
  const [task, setTask] = useState<OnboardingTask>(() => {
    const restored = restoreTask(storageKey)
    return restored && choices.some(g => g.id === restored.gatewayId) ? restored : emptyTask(choices.length === 1 ? choices[0].id : '')
  })
  const update = (patch: Partial<OnboardingTask>) => setTask(current => ({ ...current, ...patch }))
  const [view, setView] = useState<'task' | 'library'>('task')
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [draft, setDraft] = useState<Draft | null>(null)
  const [loadingDraft, setLoadingDraft] = useState(false)
  const [pack, setPack] = useState<Pack | null>(null)
  const [error, setError] = useState('')
  const [packError, setPackError] = useState('')
  const [monitorWarning, setMonitorWarning] = useState('')
  const [storageWarning, setStorageWarning] = useState(false)
  const [loading, setLoading] = useState(false)
  const [pointBusy, setPointBusy] = useState(false)
  const [search, setSearch] = useState('')
  const alive = useRef(true), request = useRef(0), pointLock = useRef(false)
  const published = catalog?.published.filter(m => m.organization_id === station?.organizationId) ?? []
  const selected = published.find(m => modelKey(m) === task.modelKey)
  const gateway = choices.find(g => g.id === task.gatewayId)
  useEffect(() => { alive.current = true; return () => { alive.current = false; request.current++ } }, [])
  useEffect(() => { if (storageKey) setStorageWarning(!storeTask(storageKey, task)) }, [storageKey, task])
  useEffect(() => {
    let active = true
    if (!station?.organizationId || adminApi.mode !== 'api') return
    void adminApi.read<Catalog>(`/sensor-model-templates?organization_id=${encodeURIComponent(station.organizationId)}`).then(value => { if (active) setCatalog(value) }).catch(() => { if (active) setError('型号库暂时无法读取，请刷新重试。未修改任何采集配置。') })
    return () => { active = false }
  }, [station?.organizationId, refresh])
  useEffect(() => {
    setPack(null); setPackError(''); setMonitorWarning('')
    if (!gateway || !station?.id || adminApi.mode !== 'api') return
    let active = true, inFlight = false
    const load = async () => {
      if (inFlight) return
      inFlight = true; setLoading(true)
      const path = `/gateways/${encodeURIComponent(gateway.id!)}`
      try {
        // Install forms must not depend on optional telemetry/runtime reads.
        const [snapshot, points] = await Promise.all([api.read<Snapshot>(`${path}/configuration`), api.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`)])
        const config: unknown = snapshot.payload ? JSON.parse(snapshot.payload) : { node_id: snapshot.node_id, buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
        if (!snapshot.binding_current || !usableConfiguration(config)) throw new Error('CONFIG_SCOPE_CHANGED')
        if (!active) return
        setPack({ snapshot, points, config, readings: [], runtime: noRuntime }); setPackError('')
        setTask(current => config.buses.some(b => b.bus_id === current.busId) ? current : { ...current, busId: config.buses[0].bus_id })
        if (task.step >= 2) {
          const results = await Promise.allSettled([
            canReadSamples ? api.read<Reading[]>(`${path}/channel-telemetry?limit=200`) : [],
            canReadRuntime ? api.read<RuntimeStatus>(`${path}/runtime-status`) : noRuntime,
          ])
          if (!active) return
          setPack({ snapshot, points, config, readings: results[0].status === 'fulfilled' ? results[0].value : [], runtime: results[1].status === 'fulfilled' ? results[1].value : noRuntime })
          setMonitorWarning(results.some(r => r.status === 'rejected') ? '读数或运行状态暂时无法读取；安装资料已可用。不会据此判定离线、无数据或接入成功。' : '')
        }
      } catch { if (active) { setPack(null); setPackError('盒子配置或测点暂时无法读取。请刷新资料；没有修改正在采集的配置。') } }
      finally { inFlight = false; if (active) setLoading(false) }
    }
    void load()
    const timer = task.step === 3 ? window.setInterval(() => { void load() }, 10000) : undefined
    return () => { active = false; if (timer !== undefined) clearInterval(timer) }
  }, [gateway?.id, station?.id, task.step, refresh, canReadSamples, canReadRuntime])
  useEffect(() => {
    if (!task.draftId || task.step !== 1 || !canEdit) return
    let active = true
    const current = ++request.current
    setLoadingDraft(true); setDraft(null)
    void adminApi.read<Draft>(`/sensor-model-templates/drafts/${encodeURIComponent(task.draftId)}`).then(value => {
      if (!active || current !== request.current) return
      if (value.organization_id !== station?.organizationId) throw new Error('DRAFT_SCOPE_CHANGED')
      if (value.status === 'PUBLISHED' && value.candidate) { update({ modelKey: `${value.template_id}:${value.candidate.version}`, step: 2, draftId: '' }); setRefresh(v => v + 1) }
      else if (value.status === 'DRAFT') setDraft(value)
      else throw new Error('DRAFT_NOT_EDITABLE')
    }).catch(() => { if (active && current === request.current) setError('这份草稿暂时无法打开或已不再可编辑。原文仍保留，请返回型号选择核对。') }).finally(() => { if (active && current === request.current) setLoadingDraft(false) })
    return () => { active = false }
  }, [task.draftId, task.step, station?.organizationId, canEdit])
  useEffect(() => {
    // Reconcile an uncertain save before offering the identical explicit retry.
    if (task.step !== 2 || !task.installation || !pack) return
    const found = pack.config.devices.find(d => d.asset_id === task.installation!.assetId && `${d.template.template_id}:${d.template.version}` === task.modelKey)
    if (found) update({ step: 3, assetId: found.asset_id })
  }, [pack, task.step, task.installation, task.modelKey])
  const continueContext = async () => {
    if (!pack || !gateway || pointLock.current || !canConfigure) return
    pointLock.current = true; setPointBusy(true); setError('')
    try {
      let pointId = task.pointId
      if (pointId === 'new') {
        const point = await api.mutate<Point>('/measurement-points', 'POST', { station_id: station!.id, name: task.newPoint.trim() }, { idempotencyKey: task.pointRequestKey })
        if (!alive.current) return
        pointId = point.point_id
      }
      update({ pointId, step: task.modelKey ? 2 : 1, installation: undefined }); setRefresh(v => v + 1)
    } catch { if (alive.current) setError('测点创建尚未确认，请用同一按钮重试；不会开始采集或重复创建。') }
    finally { pointLock.current = false; if (alive.current) setPointBusy(false) }
  }
  const install = (key: string) => { update({ modelKey: key, step: task.pointId && gateway ? 2 : 0, draftId: '', assetId: '', installation: undefined }); setDraft(null); setView('task'); setRefresh(v => v + 1) }
  const device = pack?.config.devices.find(d => d.asset_id === task.assetId && `${d.template.template_id}:${d.template.version}` === task.modelKey)
  const channels = device?.enabled ? device.channels.filter(c => c.enabled) : []
  const rows = pack && device ? channels.map(channel => ({ channel, output: device.template.outputs.find(o => o.channel_key === channel.channel_key), reading: onboardingReading(pack, device, channel), runtime: pack.runtime.channels?.find(r => r.channel_id === channel.channel_id) })) : []
  const complete = rows.length > 0 && rows.every(r => r.reading)
  const synchronized = pack && pack.snapshot.reported_revision === pack.snapshot.desired_revision && ['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)
  const conflict = pack?.config.devices.some(d => d.enabled && d.asset_id !== task.assetId && d.asset_id !== task.installation?.assetId && d.bus_id === task.busId && d.modbus_address === task.address)
  const contextBlocker = !gateway ? '先选择新探头连接的盒子。' : !pack ? '等待读取盒子配置与测点。' : !Number.isInteger(task.address) || task.address < 1 || task.address > 247 ? '填写 1–247 的探头实际通信地址。' : conflict ? '此地址已有启用的探头。请核对硬件地址，不能直接用新配置覆盖旧探头。' : task.pointId === 'new' ? !task.newPoint.trim() ? '给安装位置起一个便于识别的名字。' : '' : !pack.points.some(p => p.point_id === task.pointId) ? '请选择安装测点，或新建测点。' : ''
  const drafts = catalog?.drafts.filter(d => d.organization_id === station?.organizationId && d.status === 'DRAFT' && `${d.manufacturer} ${d.model_name}`.toLowerCase().includes(search.toLowerCase())) ?? []
  return <section className="page-section collection-workspace sensor-onboarding">
    <header className="page-title"><div><h1>接入新传感器</h1><p>{station?.name ?? '请先选择基地'} · 安装信息只填一次，全程在这里完成。</p></div>{onInventory && <button className="secondary" onClick={onInventory}>查看已有传感器</button>}</header>
    <div className="onboarding-tabs" role="tablist" aria-label="传感器接入工作区"><button role="tab" aria-selected={view === 'task'} onClick={() => setView('task')}>当前接入任务</button><button role="tab" aria-selected={view === 'library'} disabled={!!draft || loadingDraft} onClick={() => setView('library')}>型号与资料库</button></div>
    {view === 'library' ? <SensorTemplateWorkspace station={station} gateways={gateways} metrics={metrics} roles={roles} onConfigure={install} /> : <>
      <ol className="onboarding-steps" aria-label="接入进度">{steps.map((label, index) => <li key={label} aria-current={Math.min(task.step, 2) === index ? 'step' : undefined} data-complete={index < Math.min(task.step, 2)}><span>{index < Math.min(task.step, 2) ? '✓' : index + 1}</span>{label}</li>)}</ol>
      {!canEdit && <p className="boundary-note">当前账号无权编辑型号资料。</p>}
      {storageKey && <p className="onboarding-progress-note" role="status">{storageWarning ? '浏览器未能保留进度。刷新前请先保存草稿，并记下当前盒子与地址。' : '本标签页保留接入进度；协议修改请先保存草稿。刷新只核对服务器，不自动重发写入。'}{task.step > 0 && <button className="text-button" onClick={() => { if (window.confirm('另起接入任务？已保存的草稿、测点、采集配置和历史数据不会删除；未保存的修改会放弃。')) { setDraft(null); setTask(emptyTask(task.gatewayId)); setError('') } }}>另起接入任务</button>}</p>}
      {error && <p role="alert" className="form-error">{error}<button className="text-button" onClick={() => { setError(''); setRefresh(v => v + 1) }}>刷新资料</button></p>}
      {task.step > 0 && <aside className="onboarding-context" aria-label="本次安装信息"><div><strong>{gateway?.name || gateway?.code || '盒子待核对'}</strong><span>{pack?.points.find(p => p.point_id === task.pointId)?.name || task.newPoint || '测点待核对'} · {task.busId} · 地址 {task.address}</span></div>{task.step < 3 && <button className="text-button" onClick={() => { if (!draft || window.confirm('先保存协议核对修改再更换安装信息。返回后将重新打开服务器已保存的草稿，是否继续？')) { setDraft(null); update({ step: 0 }) } }}>更改安装信息</button>}</aside>}
      {packError && <p role="alert">{packError}<button className="secondary" onClick={() => setRefresh(v => v + 1)}>刷新状态</button></p>}
      {task.step === 0 && <section className="onboarding-context-form"><h2>这只探头装在哪里？</h2><p>填写的是探头已有的地址，不会改写硬件。新旧探头同地址时，请先隔离并完成改址。</p><fieldset className="collection-fields" disabled={!canConfigure || pointBusy}>
        <label>选择探头连接的盒子<select value={task.gatewayId} onChange={e => { setDraft(null); update({ gatewayId: e.target.value, busId: '', pointId: '', installation: undefined, assetId: '' }) }}><option value="">请选择盒子</option>{choices.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label>
        {pack && <><label>RS485 总线<select value={task.busId} onChange={e => update({ busId: e.target.value })}>{pack.config.buses.map(b => <option key={b.bus_id} value={b.bus_id}>{b.bus_id} · {b.baudrate} / {b.data_bits}{b.parity}{b.stop_bits}</option>)}</select></label><label>传感器实际地址<input type="number" min={1} max={247} value={task.address} onChange={e => update({ address: Number(e.target.value) })} /></label><label>安装测点<select value={task.pointId} onChange={e => update({ pointId: e.target.value })}><option value="">请选择安装位置</option>{pack.points.map(p => <option key={p.point_id} value={p.point_id}>{p.name}</option>)}<option value="new">新建测点</option></select></label>{task.pointId === 'new' && <label>新测点名称<input value={task.newPoint} maxLength={120} onChange={e => update({ newPoint: e.target.value, pointRequestKey: crypto.randomUUID() })} placeholder="例如：一号鱼塘东侧" /></label>}</>}
      </fieldset>{loading && !pack && <p role="status">正在读取盒子配置与测点…</p>}{!choices.length && <p>当前基地没有已登记盒子，请先完成“新增网关接入”。</p>}{contextBlocker && <p role="status" className="help">下一步：{contextBlocker}</p>}<button className="primary" disabled={!canConfigure || !!contextBlocker || pointBusy} onClick={() => { void continueContext() }}>{pointBusy ? '正在确认安装位置…' : '下一步：选择型号或说明书'}</button>
      </section>}
      {task.step === 1 && !task.draftId && <><h2>选择已有型号，或上传这只探头的说明书</h2><div className="onboarding-start">
        {station?.organizationId && <SensorDocumentUploader taskMode organizationId={station.organizationId} canEdit={canEdit} checkpoint={task.document} onCheckpoint={document => update({ document })} onParsed={result => update({ draftId: result.draft_id })} onDraft={draftId => update({ draftId })} />}
        <section className="onboarding-known"><h2>已有这个型号</h2><p>使用已审核型号，不必重复上传、核对或发布。</p><label>选择已发布型号<select value={task.modelKey} disabled={!canConfigure || !catalog} onChange={e => update({ modelKey: e.target.value })}><option value="">{catalog ? '请选择型号' : '正在读取型号库…'}</option>{published.map(model => <option key={modelKey(model)} value={modelKey(model)}>{model.model_name}（版本 {model.template.version}）</option>)}</select></label>{selected && <p>可采集：{selected.template.outputs.map(o => `${metrics.find(m => Number(m.code) === o.metric_code)?.name ?? o.channel_key}（${o.unit}）`).join('、')}</p>}<button className="primary" disabled={!canConfigure || !selected} onClick={() => install(task.modelKey)}>使用这个型号接入</button></section>
        {!!catalog?.drafts.some(d => d.organization_id === station?.organizationId && d.status === 'DRAFT') && <details className="onboarding-resume"><summary>继续一份未完成的草稿</summary><label>查找未完成草稿<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="输入厂家或型号" /></label><p>{drafts.length} 份草稿；同名草稿用记录尾号区分，不会自动合并或发布。</p>{drafts.slice(0, 10).map(d => <div key={d.draft_id}><span>{d.model_name || '型号待确认'}<small className="asset-code">记录 …{d.draft_id.slice(-8)}</small></span><button className="secondary" disabled={!canEdit} onClick={() => update({ draftId: d.draft_id })}>继续核对</button></div>)}{drafts.length > 10 && <p>还有 {drafts.length - 10} 份，请输入型号缩小范围。</p>}</details>}
      </div></>}
      {task.step === 1 && loadingDraft && <p role="status">正在打开本次识别草稿…</p>}
      {task.step === 1 && task.draftId && !loadingDraft && <>{draft && station?.organizationId && canEdit && <TemplateEditor inline key={draft.draft_id} organizationId={station.organizationId} gateways={choices} metrics={metrics} draft={draft} connection={task} onSavedDraft={value => setDraft(value)} onClose={() => { setDraft(null); update({ draftId: '' }) }} onDone={() => { setDraft(null); update({ draftId: '' }); setRefresh(v => v + 1) }} onPublished={install} />}{!draft && <button className="secondary" onClick={() => update({ draftId: '' })}>返回说明书与型号选择</button>}</>}
      {task.step === 2 && <><h2>确认后启动正式采集</h2><p>型号：{selected?.model_name ?? '正在读取型号…'}。安装位置与地址沿用上面的信息，不需要重填。</p>{monitorWarning && <p role="status" className="boundary-note">{monitorWarning}</p>}{loading && !pack && <p role="status">正在读取安装资料…</p>}
        {pack && station?.id && selected && canConfigure && <CollectionEditor inline fixedContext key={`${task.gatewayId}:${task.modelKey}`} edit={{ configuration: pack.config, revision: pack.snapshot.desired_revision, initialAddress: task.address, initialPointId: task.pointId, initialBusId: task.busId }} checkpoint={task.installation} onCheckpoint={installation => update({ installation })} gatewayId={task.gatewayId} stationId={station.id} models={[selected]} points={pack.points} metrics={metrics} preferredTemplateKey={task.modelKey} onClose={() => update({ step: 1, modelKey: '', installation: undefined })} onSaved={assetId => { update({ assetId, step: 3 }); setRefresh(v => v + 1) }} />}
      </>}
      {task.step === 3 && <><h2>{complete ? '已收到这只探头的新数据' : '配置已保存，正在核对设备和数据'}</h2>{monitorWarning && <p role="alert">{monitorWarning}</p>}
        <ol className="onboarding-checks" role="status"><li><strong>后台配置</strong>已保存，不等于设备已生效。</li><li><strong>设备同步</strong>{pack ? synchronized ? `设备已确认版本 ${pack.snapshot.reported_revision}` : `等待设备确认：目标 ${pack.snapshot.desired_revision} / 实际 ${pack.snapshot.reported_revision ?? '尚未回报'}` : '正在核对设备回执…'}</li><li><strong>数据库读数</strong>{complete ? `${rows.length} 个启用指标已收到当前配置的新读数。` : !canReadSamples ? '当前账号无权查看采样，需由有权人员核对入库。' : '等待当前探头、当前绑定的新数据；旧读数不会当作接入成功。'}</li></ol>
        {pack && !device && <p role="alert">当前配置中未找到本次传感器，可能已被其他操作修改。请到“传感器采集配置”核对；本页不会自动重新新增。</p>}
        {!!rows.length && <div className="table-frame"><table><thead><tr><th>指标</th><th>最新读数</th><th>采样时间 / 状态</th></tr></thead><tbody>{rows.map(row => <tr key={row.channel.channel_id}><td>{metrics.find(m => Number(m.code) === row.output?.metric_code)?.name ?? row.output?.channel_key}</td><td>{row.reading ? `${number(row.reading.value)} ${row.reading.unit}` : '尚无新读数'}</td><td>{row.reading ? <>{new Date(row.reading.observed_at_ms).toLocaleString()}<small className="asset-code">质量：{row.reading.quality === 'SUSPECT' ? '存疑' : row.reading.quality === 'GOOD' ? '合格' : '待核验'} · 标定：{row.reading.calibration_state === 'VERIFIED' ? '已核验' : '待核对'}</small></> : row.runtime?.status === 'TIMEOUT' ? '读取超时，请检查供电、接线和实际地址' : row.runtime?.status === 'READ_ERROR' ? '读取异常，请检查供电、接线和实际地址' : !canReadSamples ? '无权查看读数' : '等待采样'}</td></tr>)}</tbody></table></div>}
        <p className="help">每 10 秒核对回执与入库。接入成功不代表完成标定；大屏展示还受当前账号和基地发布状态限制。</p><div className="mutation-footer"><button className="secondary" onClick={() => setRefresh(v => v + 1)} disabled={loading}>{loading ? '正在刷新…' : '刷新状态'}</button>{complete && station?.id && <a className="primary onboarding-screen-link" href={`/screens/base/${encodeURIComponent(station.id)}`} target="_blank" rel="noreferrer">查看基地大屏</a>}{complete && <button className="secondary" onClick={() => { setDraft(null); setTask(emptyTask(task.gatewayId)) }}>接入下一只探头</button>}</div>
      </>}
      <details className="onboarding-maintenance"><summary>高级工具：硬件改地址与总线维护（不是新增采集）</summary><p>配置中的“实际地址”只告诉盒子从哪里读。需改写探头地址时，必须按要求隔离其他探头并读回校验；不要在多探头同地址时执行。</p><a href={`/?station_id=${encodeURIComponent(station?.id ?? '')}&workspace=sensor-config`}>打开硬件维护与已有采集配置</a></details>
    </>}
  </section>
}
