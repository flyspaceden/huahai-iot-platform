import { probeReferenceName } from './probeReference'
import {abbreviateIdentifier} from './identifierText'
import { baseSampleTime, sampleInstant, useBaseBusinessTimezone } from './baseSampleTime'
import { useEffect, useRef, useState } from 'react'
import { useAdminPond, useInstallationApi, pondAccessEnded } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import SensorInitialOnboarding from './SensorInitialOnboarding'
import { adminApi } from './api'
import { busName, emptyConfiguration, soleBus } from './busName'
import type { Gateway, ProtocolMetric, Station } from './types'
import SensorTemplateWorkspace, { TemplateEditor, type Catalog, type Draft, type Published } from './SensorTemplateWorkspace'
import SensorDocumentUploader from './SensorDocumentUploader'
import SensorAddressMaintenance from './SensorAddressMaintenance'
import { CollectionEditor } from './SensorConfigurationWorkspace'
import { calibrationStatusText, usableConfiguration, type CollectionConfig, type Point, type Reading, type RuntimeStatus, type Snapshot, type PhysicalSensor } from './collectionConfig'
import { clearTask, emptyTask, restoreTask, sensorTaskKey, storeTask, type OnboardingTask } from './sensorOnboardingTask'
import './sensor-onboarding.css'
import { Button, PageHeader, Table } from './design'

const modelKey = (model: Published) => `${model.template.template_id}:${model.template.version}`
const steps = ['选择探头', '检查并接入', '接收数据']
type Pack = { snapshot: Snapshot; config: CollectionConfig; points: Point[]; readings: Reading[]; runtime: RuntimeStatus }
const number = (value: number) => Number(value.toPrecision(6)).toLocaleString(undefined, { maximumFractionDigits: 6 })
const noRuntime: RuntimeStatus = { app_version: null, queue_pending: null, clock_valid: null, reported_at: null, channels: [] }

// 接入记录按本次探头和已应用版本核对；采样新鲜度单独显示。
export function onboardingReading(pack: Pack, device: PhysicalSensor, channel: PhysicalSensor['channels'][number], now = Date.now()) {
  if (!pack.snapshot.binding_current || pack.snapshot.reported_revision !== pack.snapshot.desired_revision || !['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)) return undefined
  return pack.readings.filter(r => r.channel_id === channel.channel_id && r.asset_id === device.asset_id && r.point_id === device.point_id && r.binding_revision === channel.binding_revision && r.config_revision === pack.snapshot.desired_revision && Number.isFinite(r.value) && Number.isFinite(r.observed_at_ms) && r.observed_at_ms > 0 && r.observed_at_ms <= now + 30000).sort((a, b) => b.observed_at_ms - a.observed_at_ms)[0]
}

/** 本次接入进度（给加探头引导记“上次做到哪”）：step 0–1 选择探头，2 检查并接入，3 接收数据；complete = 已收到这只探头的新数据。 */
export type TaskProgress = { step: number; modelName: string; complete: boolean }
type Props = { station?: Station; gateways: Gateway[]; metrics: ProtocolMetric[]; roles: string[]; accountId?: string; onInventory?: () => void; onProgress?: (progress: TaskProgress) => void
  /** 加探头引导：只给这一台盒子加探头，进度按盒子分开存 */
  boxId?: string }
export default function SensorOnboardingWorkspace(props: Props) {
  const pond=useAdminPond(), permission=usePermissionCheck()
  const legacy=props.roles.some(role=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(role))
  const full=permission('/gateways/object/configuration','POST',legacy), create=permission('/sensors','POST',legacy), initial=permission('/sensor-initializations','POST',false)
  const requested=new URLSearchParams(window.location.search).get('initial')==='true'
  if (pond && (requested || create&&!full)) return initial
    ? <SensorInitialOnboarding key={pond.scopeKey} accountId={props.accountId} station={props.station} gateways={props.gateways} onInventory={props.onInventory}/>
    : <p className="boundary-note">当前账号无法使用新探头首次接入服务</p>
  return <TaskWorkspace key={`${props.accountId}:${props.roles.join('|')}:${props.station?.organizationId}:${props.station?.id}:${pond?.scopeKey ?? ''}`} {...props} />
}

function TaskWorkspace({ station, gateways, metrics, roles, accountId, onInventory, onProgress, boxId }: Props) {
  const api=useInstallationApi(), pond=useAdminPond(), permission=usePermissionCheck()
  const businessTimezone=useBaseBusinessTimezone()
  const legacy=roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r))
  const canConfigure=adminApi.mode==='api' && (!pond || pond.canWrite) && permission('/gateways/object/configuration','POST',legacy)
  const canReadSamples=permission('/gateways/object/channel-telemetry','GET',true)
  const canReadRuntime=permission('/gateways/object/runtime-status','GET',true)
  const canProbe=permission('/gateways/object/diagnostic-reads','POST',legacy) && permission('/gateways/object/diagnostic-reads/object','GET',legacy)
  const canMaintain=permission('/gateways/object/address-changes','POST',legacy)
  const canEdit=canConfigure && permission('/sensor-model-templates/drafts','POST',legacy)
  const choices = gateways.filter(g => g.id && g.stationCode === station?.code)
  const storageKey = canConfigure && accountId && station?.id && station.organizationId ? sensorTaskKey(accountId, station.organizationId, station.id, pond?.unit?.unit_id, boxId) : undefined
  const [task, setTask] = useState<OnboardingTask>(() => {
    const restored = restoreTask(storageKey)
    const params = new URLSearchParams(window.location.search)
    const newContext = (params.has('gateway_id') && params.get('gateway_id') !== restored?.gatewayId)
      || params.has('address') || params.has('bus_id') || params.has('template')
    if (restored && (restored.step === 2 && restored.installation?.preview || !newContext)) return restored
    const fresh = emptyTask(params.get('gateway_id') ?? (choices.length === 1 ? choices[0].id : ''))
    const address = Number(params.get('address'))
    return { ...fresh, busId: params.get('bus_id') ?? '', address: Number.isInteger(address) && address >= 1 && address <= 247 ? address : 0, modelKey: params.get('template') ?? '' }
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
  const [modelTools, setModelTools] = useState(false)
  const [maintenance, setMaintenance] = useState(false)
  const alive = useRef(true), request = useRef(0), pointLock = useRef(false)
  const loadedGateway = useRef('')
  const published = catalog?.published.filter(m => m.organization_id === station?.organizationId) ?? []
  const selected = published.find(m => modelKey(m) === task.modelKey)
  const gateway = choices.find(g => g.id === task.gatewayId)
  const phase = task.step === 3 ? 2 : task.step === 2 ? 1 : 0
  const reviewing = task.step === 1 && !!task.draftId
  const savePending = task.step === 2 && !!task.installation?.preview
  useEffect(() => { if (!task.gatewayId && choices.length === 1) update({ gatewayId: choices[0].id }) }, [choices.length, choices[0]?.id, task.gatewayId])
  useEffect(() => {
    if (!gateway) return
    const params = new URLSearchParams(window.location.search)
    if (!params.has('address') && !params.has('bus_id') && !params.has('template')) return
    params.delete('address'); params.delete('template')
    params.delete('bus_id')
    window.history.replaceState(null, '', window.location.pathname + (params.size ? '?' + params : ''))
  }, [gateway?.id])
  useEffect(() => { alive.current = true; return () => { alive.current = false; request.current++ } }, [])
  useEffect(() => {
    let active = true
    if (!station?.organizationId || adminApi.mode !== 'api') return
    void adminApi.read<Catalog>(`/sensor-model-templates?organization_id=${encodeURIComponent(station.organizationId)}&summary=true`).then(value => { if (active) setCatalog(value) }).catch(() => { if (active) setError('型号库暂时无法读取，请刷新重试。未修改任何采集配置。') })
    return () => { active = false }
  }, [station?.organizationId, refresh])
  useEffect(() => {
    if (loadedGateway.current !== (gateway?.id ?? '')) { setPack(null); loadedGateway.current = gateway?.id ?? '' }
    setPackError(''); setMonitorWarning('')
    if (!gateway || !station?.id || adminApi.mode !== 'api') return
    let active = true, inFlight = false, controller: AbortController | undefined
    let points: Point[] | null = null
    const load = async () => {
      if (inFlight) return
      inFlight = true; setLoading(true)
      controller = new AbortController()
      const signal = controller.signal, deadline = window.setTimeout(() => controller?.abort(), 12000)
      const path = `/gateways/${encodeURIComponent(gateway.id!)}`
      const read = async <T,>(target: string): Promise<T> => {
        signal.throwIfAborted()
        let cancel!: () => void
        const cancelled = new Promise<never>((_resolve, reject) => { cancel = () => reject(signal.reason); signal.addEventListener('abort', cancel, { once: true }) })
        try { return await Promise.race([api.read<T>(target, signal), cancelled]) }
        finally { signal.removeEventListener('abort', cancel) }
      }
      try {
        const [snapshot, currentPoints] = await Promise.all([read<Snapshot>(`${path}/configuration`), points ? Promise.resolve(points) : read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`)])
        const config: unknown = snapshot.payload ? JSON.parse(snapshot.payload) : emptyConfiguration(snapshot.node_id, snapshot.bus_ids)
        if (!snapshot.binding_current || !usableConfiguration(config)) throw new Error('CONFIG_SCOPE_CHANGED')
        if (!active) return
        points = currentPoints
        const base = { snapshot, points: currentPoints, config }
        setPackError('')
        // 只有一路时直接用它（地址栏带来的名字对不上也以配置为准）；多路留给用户选
        const only = soleBus(config)
        setTask(current => only && current.step < 2 && current.busId !== only ? { ...current, busId: only } : current)
        setPack(previous => ({ ...base, readings: previous?.snapshot.desired_revision === snapshot.desired_revision ? previous.readings : [], runtime: previous?.runtime ?? noRuntime }))
        if (task.step === 3) {
          const results = await Promise.allSettled([
            canReadSamples ? read<Reading[]>(`${path}/channel-telemetry?limit=200&latest_only=true`) : [],
            canReadRuntime ? read<RuntimeStatus>(`${path}/runtime-status`) : noRuntime,
          ])
          if (!active) return
          if (results.some(result => result.status === 'rejected' && pondAccessEnded(result.reason))) { setPack(null); setPackError('访问权限已变化，请重新读取。'); return }
          setPack(previous => ({ ...base, readings: results[0].status === 'fulfilled' ? results[0].value : previous?.readings ?? [], runtime: results[1].status === 'fulfilled' ? results[1].value : previous?.runtime ?? noRuntime }))
          setMonitorWarning(results.some(r => r.status === 'rejected') ? '更新未完成，显示上次读取结果。' : '')
        }
      } catch (reason) {
        if (active) {
          if (pondAccessEnded(reason) || reason instanceof Error && reason.message === 'CONFIG_SCOPE_CHANGED') setPack(null)
          setPackError('资料暂未更新，请重试。')
        }
      } finally { window.clearTimeout(deadline); inFlight = false; if (active) setLoading(false) }
    }
    void load()
    const timer = task.step === 3 ? window.setInterval(() => { void load() }, 10000) : undefined
    return () => { active = false; controller?.abort(); if (timer !== undefined) clearInterval(timer) }
  }, [gateway?.id, station?.id, task.step, refresh, canReadSamples, canReadRuntime])
  useEffect(() => {
    if (!task.draftId || task.step !== 1 || !canEdit) return
    let active = true
    const current = ++request.current
    setLoadingDraft(true); setDraft(null)
    void adminApi.read<Draft>(`/sensor-model-templates/drafts/${encodeURIComponent(task.draftId)}`).then(value => {
      if (!active || current !== request.current) return
      if (value.organization_id !== station?.organizationId) throw new Error('DRAFT_SCOPE_CHANGED')
      if (value.status === 'PUBLISHED' && value.candidate) { install(`${value.template_id}:${value.candidate.version}`) }
      else if (value.status === 'DRAFT') setDraft(value)
      else throw new Error('DRAFT_NOT_EDITABLE')
    }).catch(() => { if (active && current === request.current) setError('这份草稿暂时无法打开或已不再可编辑。原文仍保留，请返回型号选择核对。') }).finally(() => { if (active && current === request.current) setLoadingDraft(false) })
    return () => { active = false }
  }, [task.draftId, task.step, station?.organizationId, canEdit])
  useEffect(() => {
    // Reconcile an uncertain save before offering the identical explicit retry.
    if (task.step !== 2 || !task.installation || !pack) return
    const found = pack.config.devices.find(d => d.asset_id === task.installation!.assetId && `${d.template.template_id}:${d.template.version}` === task.modelKey)
    if (found) update({ step: 3, assetId: found.asset_id, installation: undefined })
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
      update({ pointId, step: 2, draftId: '', installation: undefined }); setRefresh(v => v + 1)
    } catch { if (alive.current) setError('测点创建尚未确认，请用同一按钮重试；不会开始采集或重复创建。') }
    finally { pointLock.current = false; if (alive.current) setPointBusy(false) }
  }
  const install = (key: string) => { update({ modelKey: key, step: !contextBlocker && task.pointId !== 'new' ? 2 : 0, draftId: '', assetId: '', installation: undefined }); setDraft(null); setView('task'); setRefresh(v => v + 1) }
  const startDraft = (draftId: string) => update({ step: 1, draftId })
  const restart = () => { setDraft(null); setTask(emptyTask(gateway?.id ?? (choices.length === 1 ? choices[0].id : ''))); setError('') }
  const device = pack?.config.devices.find(d => d.asset_id === task.assetId && `${d.template.template_id}:${d.template.version}` === task.modelKey)
  const channels = device?.enabled ? device.channels.filter(c => c.enabled) : []
  const rows = pack && device ? channels.map(channel => ({ channel, output: device.template.outputs.find(o => o.channel_key === channel.channel_key), reading: onboardingReading(pack, device, channel), runtime: pack.runtime.channels?.find(r => r.channel_id === channel.channel_id) })) : []
  const complete = rows.length > 0 && rows.every(r => r.reading)
  // 已收到这只探头的新数据就算做完：不再留进度，下次进来从头加新探头（不会被当成“没做完”自动恢复）
  const finished = task.step === 3 && complete
  useEffect(() => { if (!storageKey) return; if (finished) clearTask(storageKey); else setStorageWarning(!storeTask(storageKey, task)) }, [storageKey, task, finished])
  const progressRef = useRef(onProgress); progressRef.current = onProgress
  useEffect(() => { progressRef.current?.({ step: task.step, modelName: selected?.model_name ?? '', complete: finished }) }, [task.step, selected?.model_name, finished])
  const delayed = device ? rows.filter(row => row.reading && Date.now() - row.reading.observed_at_ms > Math.max(90000, device.interval_seconds * 3000)).length : 0
  const synchronized = pack && pack.snapshot.reported_revision === pack.snapshot.desired_revision && ['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)
  const conflict = pack?.config.devices.find(d => d.enabled && d.asset_id !== task.assetId && d.asset_id !== task.installation?.assetId && d.bus_id === task.busId && d.modbus_address === task.address)
  const conflictName = conflict && (pack?.points.find(p => p.point_id === conflict.point_id)?.name || published.find(m => modelKey(m) === `${conflict.template.template_id}:${conflict.template.version}`)?.model_name || '已有探头')
  const validAddress = Number.isInteger(task.address) && task.address >= 1 && task.address <= 247
  const selectedBus = pack?.config.buses.find(b => b.bus_id === task.busId)
  const busCount = pack?.config.buses.length ?? 1
  const pointReady = task.pointId === 'new' ? !!task.newPoint.trim() : pack?.points.some(p => p.point_id === task.pointId)
  const contextBlocker = !gateway || !pack || !selectedBus || !validAddress || !!conflict || !pointReady
  const drafts = catalog?.drafts.filter(d => d.organization_id === station?.organizationId && d.status === 'DRAFT' && `${d.manufacturer} ${d.model_name}`.toLowerCase().includes(search.toLowerCase())) ?? []
  const location = pack?.points.find(p => p.point_id === (device?.point_id ?? task.pointId))?.name || task.newPoint
  const pointLabels = (model: Published) => model.template.outputs.map(o => `${metrics.find(m => Number(m.code) === o.metric_code)?.name ?? `指标 ${o.metric_code}`}${['—', '-'].includes(o.unit) ? '' : `（${o.unit}）`}`)
  const contextHint = !canConfigure ? '当前账号无法新增传感器' : !selected ? '先选择探头型号' : !gateway ? '请选择连接的盒子' : packError ? '请先重新读取接入资料' : !pack ? '正在读取安装资料' : !pointReady ? task.pointId === 'new' ? '请填写新测点名称' : '请选择安装测点' : !validAddress ? '请填写探头实际地址（1–247）' : conflict ? `地址 ${task.address} 已被使用` : !selectedBus ? '请选择接在哪一路' : ''
  return <section className="page-section collection-workspace sensor-onboarding">
    <PageHeader title="接入新传感器" actions={<>
      {canEdit && !reviewing && !savePending && <Button variant="text" onClick={() => setView(view === 'task' ? 'library' : 'task')}>{view === 'task' ? '管理型号资料' : '返回本次接入'}</Button>}
      {onInventory && <Button onClick={onInventory}>查看已有传感器</Button>}
    </>} />
    {view === 'library' ? <SensorTemplateWorkspace station={station} gateways={gateways} metrics={metrics} roles={roles} onConfigure={install} /> : <>
      <ol className="onboarding-steps" aria-label="接入进度">{steps.map((label, index) => <li key={label} aria-current={phase === index ? 'step' : undefined} data-complete={index < phase}><span>{index < phase ? '✓' : index + 1}</span>{label}</li>)}</ol>
      {storageWarning && <p role="status">浏览器未能记住本次进度。</p>}
      {error && <div role="alert" className="form-error">{error}<Button variant="text" onClick={() => { setError(''); setRefresh(v => v + 1) }}>刷新资料</Button></div>}
      {packError && <div role="alert" className="form-error">{packError}<Button variant="text" onClick={() => setRefresh(v => v + 1)}>重新读取</Button></div>}
      {loading && !pack && <p role="status">正在读取盒子与测点…</p>}
      {task.step < 2 && !reviewing && <section className="onboarding-form" aria-label="安装资料"><p className="onboarding-auto-note">已安装程序的盒子可直接添加探头。选择已有型号和实际地址后，后台下发配置并自动核对设备确认与新数据。</p><div className="onboarding-install-grid"><div>
        <fieldset className="collection-fields onboarding-fields" disabled={!canConfigure || pointBusy}>
          <label>探头型号<select value={task.modelKey} onChange={e => update({ modelKey: e.target.value, installation: undefined, ...(task.modelKey && pack ? { busId: soleBus(pack.config) } : {}) })}>
            <option value="">{catalog ? '请选择已发布型号' : '正在读取型号库…'}</option>
            {published.map(model => <option key={modelKey(model)} value={modelKey(model)}>{model.model_name}（版本 {model.template.version}）</option>)}
          </select></label>
          <label>连接的盒子<select value={gateway?.id ?? ''} onChange={e => { setMaintenance(false); update({ gatewayId: e.target.value, busId: '', pointId: '', address: 0, installation: undefined }) }}>
            <option value="">请选择盒子</option>{choices.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}
          </select></label>
          {pack && <>
            <label>安装测点<select value={task.pointId} onChange={e => update({ pointId: e.target.value })}>
              <option value="">请选择安装位置</option>{pack.points.map(p => <option key={p.point_id} value={p.point_id}>{p.name}</option>)}<option value="new">新建测点</option>
            </select></label>
            <div><label>探头实际地址<input type="number" min={1} max={247} placeholder="例如 20" value={task.address || ''} onChange={e => update({ address: Number(e.target.value) })} /></label></div>
            {task.pointId === 'new' && <label>新测点名称<input value={task.newPoint} maxLength={120} onChange={e => update({ newPoint: e.target.value, pointRequestKey: crypto.randomUUID() })} placeholder="例如：一号塘东侧" /></label>}
            {busCount > 1 && <label>接在哪一路<select value={selectedBus?.bus_id ?? ''} onChange={e => update({ busId: e.target.value })}><option value="">请选择</option>{pack.config.buses.map(b => <option key={b.bus_id} value={b.bus_id}>{abbreviateIdentifier(busName(b.bus_id, busCount))}</option>)}</select></label>}
          </>}
        </fieldset>
        
        {conflict && <p role="alert" className="form-error">地址 {task.address} 已用于{conflictName}。请核对新探头地址。</p>}
        {task.address !== 0 && !validAddress && <p role="alert" className="form-error">地址须为 1–247 的整数。</p>}
        {!choices.length && !pond?.gatewaysLoading && <p role="status">当前范围没有可用的盒子。</p>}
        <div className="onboarding-actions onboarding-task-footer">{contextHint && <span className="onboarding-next-hint" role="status">{contextHint}</span>}<Button variant="primary" disabled={!canConfigure || contextBlocker || !selected || pointBusy || !!packError} onClick={() => { void continueContext() }}>{pointBusy ? '正在准备…' : '下一步：检查连接'}</Button></div>
        </div><aside className="onboarding-selection" aria-label="本次接入概要" data-empty={!selected}><strong>{selected?.model_name || '选择型号后查看采集指标'}</strong>{selected && <><span className="onboarding-output-count">{selected.template.outputs.length} 项采集指标</span><div className="onboarding-metrics" aria-label="本型号采集指标">{pointLabels(selected).map(label => <span key={label}>{label}</span>)}</div>{selectedBus && <details className="onboarding-connection"><summary>通信参数</summary><p>{selectedBus.baudrate} / {selectedBus.data_bits}{selectedBus.parity}{selectedBus.stop_bits}</p></details>}</>}</aside></div>
        {canEdit && station?.organizationId && <details className="onboarding-advanced" open={modelTools} onToggle={event => setModelTools(event.currentTarget.open)}>
          <summary>找不到型号？添加型号资料</summary>
          {modelTools && <>
            <SensorDocumentUploader taskMode organizationId={station.organizationId} canEdit={canEdit} checkpoint={task.document} onCheckpoint={document => update({ document })} onParsed={result => startDraft(result.draft_id)} onDraft={startDraft} />
            {!!catalog?.drafts.some(d => d.organization_id === station.organizationId && d.status === 'DRAFT') && <div className="onboarding-resume">
              <label>查找未完成草稿<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder="输入厂家或型号" /></label>
              {drafts.slice(0, 10).map(d => <div key={d.draft_id}><span>{d.model_name || '型号待确认'} <small>…{d.draft_id.slice(-8)}</small></span><Button onClick={() => startDraft(d.draft_id)}>继续核对</Button></div>)}
              {drafts.length > 10 && <p>还有 {drafts.length - 10} 份，请输入型号缩小范围。</p>}
            </div>}
          </>}
        </details>}
        {canConfigure && canMaintain && gateway && pack && <details className="onboarding-advanced" open={maintenance} onToggle={event => setMaintenance(event.currentTarget.open)}>
          <summary>硬件地址工具</summary>
          {maintenance && <SensorAddressMaintenance gatewayId={gateway.id!} configuration={pack.config} ready={!!synchronized && pack.snapshot.sync_status === 'APPLIED'} onApplied={(address, busId) => { update({ address, busId }); setMaintenance(false) }} />}
        </details>}
      </section>}
      {reviewing && loadingDraft && <p role="status">正在打开型号草稿…</p>}
      {reviewing && !loadingDraft && (draft && station?.organizationId && canEdit ? <TemplateEditor inline key={draft.draft_id} organizationId={station.organizationId} gateways={choices} metrics={metrics} draft={draft} connection={{ ...task, busCount: pack?.config.buses.length }} onSavedDraft={setDraft} onClose={() => { setDraft(null); update({ step: 0, draftId: '' }) }} onDone={() => { setDraft(null); update({ step: 0, draftId: '' }); setRefresh(v => v + 1) }} onPublished={install} /> : <Button onClick={() => update({ step: 0, draftId: '' })}>返回安装资料</Button>)}
      {task.step >= 2 && <aside className="onboarding-context" aria-label="本次安装信息">
        <strong>{selected?.model_name ?? '本次探头'}</strong><span>{[gateway?.name || gateway?.code, location, pack && busName(device?.bus_id ?? task.busId, busCount), `地址 ${device?.modbus_address ?? task.address}`].filter(Boolean).join(' · ')}</span>
      </aside>}
      {task.step === 2 && pack && station?.id && selected && canConfigure && (selectedBus || savePending) && <CollectionEditor
        inline fixedContext key={`${task.gatewayId}:${task.modelKey}`} edit={{ configuration: pack.config, revision: pack.snapshot.desired_revision, initialAddress: task.address, initialPointId: task.pointId, initialBusId: task.busId }}
        checkpoint={task.installation} onCheckpoint={installation => { const next = { ...task, installation }; if (storageKey) setStorageWarning(!storeTask(storageKey, next)); setTask(next) }}
        gatewayId={task.gatewayId} stationId={station.id} models={[selected]} points={pack.points} metrics={metrics} preferredTemplateKey={task.modelKey}
        probeGateway={canProbe ? gateway : undefined} onRefresh={() => setRefresh(v => v + 1)}
        onClose={() => update({ step: 0, installation: undefined })} onSaved={assetId => { update({ assetId, step: 3, installation: undefined }); setRefresh(v => v + 1) }} />}
      {task.step === 2 && pack && !selectedBus && !savePending && <div role="alert" className="form-error">原来接的那一路已不可用。<Button variant="text" onClick={() => update({ step: 0, busId: '' })}>重新选择</Button></div>}
      {task.step === 2 && catalog && !selected && !savePending && <div role="alert" className="form-error">原型号已不可用。<Button variant="text" onClick={() => update({ step: 0, modelKey: '' })}>重新选择型号</Button></div>}
      {task.step === 3 && <><div className="onboarding-result-title"><h2>{complete ? '已收到这只探头的新数据' : device?.enabled === false ? '已保存，采集暂未启用' : '配置已保存，正在核对设备和数据'}</h2><span className="onboarding-live-indicator" data-updating={loading}>{loading ? '更新中' : '自动更新'}</span></div>{monitorWarning && <p role="alert">{monitorWarning}</p>}
        {!gateway && !pond?.gatewaysLoading && <p role="status">这次接入的盒子已不在当前塘口。</p>}
        <ol className="onboarding-checks" aria-label="接入结果"><li data-state="done"><strong>采集配置</strong>已保存</li><li data-state={synchronized ? 'done' : pack?.snapshot.sync_status === 'FAILED' ? 'error' : 'pending'}><strong>盒子确认</strong>{pack ? synchronized ? `设备已确认版本 ${pack.snapshot.reported_revision}` : pack.snapshot.sync_status === 'FAILED' ? '同步失败，请查看盒子状态' : `等待设备确认：目标 ${pack.snapshot.desired_revision} / 实际 ${pack.snapshot.reported_revision ?? '尚未回报'}` : '正在核对设备回执…'}</li><li data-state={complete ? 'done' : 'pending'}><strong>新数据</strong>{complete ? `${rows.length} 项读数已入库${delayed ? '，部分采样较早' : ''}` : device?.enabled === false ? '采集未启用' : !canReadSamples ? '请由有权人员核对入库' : '等待这只探头的新数据'}</li></ol>
        {pack && !device && <p role="alert">当前配置中未找到本次传感器，可能已被其他操作修改。请到“传感器采集配置”核对；本页不会自动重新新增。</p>}
        {!!rows.length && <Table className="onboarding-readings" caption="本次读数" rows={rows} rowKey={row => row.channel.channel_id} columns={[
{ key: 'c0', title: '指标', minWidth: 140, render: row => <>{probeReferenceName(row.output?.metric_code, row.reading?.source_type ?? 'DEVICE') ?? metrics.find(m => Number(m.code) === row.output?.metric_code)?.name ?? row.output?.channel_key}</> },
{ key: 'c1', title: '最新读数', minWidth: 140, render: row => <>{row.reading ? `${number(row.reading.value)} ${row.reading.unit}` : '尚无新读数'}</> },
{ key: 'c2', title: '采样时间 / 状态', minWidth: 260, render: row => <>{row.reading ? <><time className="onboarding-reading-time" dateTime={sampleInstant(row.reading.observed_at_ms)} title={sampleInstant(row.reading.observed_at_ms)}>{baseSampleTime(row.reading.observed_at_ms,businessTimezone)}{device && Date.now() - row.reading.observed_at_ms > Math.max(90000, device.interval_seconds * 3000) && <small className="asset-code">采样较早，请留意更新时间</small>}</time><small className="asset-code">{row.reading.calibration_state === 'AUTO_CHECKED' ? '自动检查通过' : <>质量：{row.reading.quality === 'SUSPECT' ? '存疑' : row.reading.quality === 'GOOD' ? '合格' : '待核验'} · 校准：{Object.hasOwn(calibrationStatusText, row.reading.calibration_state) ? calibrationStatusText[row.reading.calibration_state] : '待核对'}</>}</small></> : row.runtime?.status === 'TIMEOUT' ? '读取超时，请检查供电、接线和实际地址' : row.runtime?.status === 'READ_ERROR' ? '读取异常，请检查供电、接线和实际地址' : !canReadSamples ? '无权查看读数' : '等待采样'}</> }
]} />}
        {!complete && !!pack?.runtime.queue_pending && <p role="status">盒子待上传 {pack.runtime.queue_pending} 条数据。</p>}
        <div className="onboarding-actions onboarding-result-actions">{gateway && <Button onClick={() => setRefresh(v => v + 1)} disabled={loading}>{loading ? '正在更新…' : '刷新状态'}</Button>}{complete && station?.id && <a className="primary onboarding-screen-link" href={`/screens/base/${encodeURIComponent(station.id)}`} target="_blank" rel="noreferrer">查看基地大屏</a>}<Button onClick={restart}>加一只新探头</Button></div>
      </>}
    </>}
  </section>
}
