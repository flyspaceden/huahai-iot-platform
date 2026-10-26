import { useAdminPond,usePondApi } from './AdminPondContext'
import { usePermissionCheck } from './PermissionContext'
import { useEffect, useRef, useState } from 'react'
import { adminApi } from './api'
import type { Gateway, ProtocolMetric, Station } from './types'
import SensorTemplateWorkspace, { TemplateEditor, type Catalog, type Draft, type Published } from './SensorTemplateWorkspace'
import SensorDocumentUploader from './SensorDocumentUploader'
import SensorInitialOnboarding from './SensorInitialOnboarding'
import { CollectionEditor, usableConfiguration, readStatusText, calibrationStatusText, type CollectionConfig, type Point, type Reading, type RuntimeStatus, type Snapshot, type PhysicalSensor } from './SensorConfigurationWorkspace'
import './sensor-onboarding.css'

const modelKey = (model: Published) => `${model.template.template_id}:${model.template.version}`
const steps = ['选择说明书或型号', '核对协议与试采', '安装并同步', '查看新数据']
type Pack = { snapshot: Snapshot; config: CollectionConfig; points: Point[]; readings: Reading[]; runtime: RuntimeStatus }
const number = (value: number) => Number(value.toPrecision(6)).toLocaleString(undefined, { maximumFractionDigits: 6 })

// The monitoring gate deliberately requires the *current* asset, point,
// channel binding, acknowledged revision and freshness. An old reading or
// a saved desired configuration is never a successful new-sensor result.
export function onboardingReading(pack: Pack, device: PhysicalSensor, channel: PhysicalSensor['channels'][number], now = Date.now()) {
  if (!pack.snapshot.binding_current || pack.snapshot.reported_revision !== pack.snapshot.desired_revision || !['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)) return undefined
  return pack.readings.filter(r => r.channel_id === channel.channel_id && r.asset_id === device.asset_id && r.point_id === device.point_id && r.binding_revision === channel.binding_revision && r.config_revision === pack.snapshot.desired_revision && Number.isFinite(r.value) && r.observed_at_ms <= now + 30000 && now - r.observed_at_ms <= Math.max(90000, device.interval_seconds * 3000)).sort((a, b) => b.observed_at_ms - a.observed_at_ms)[0]
}

export default function SensorOnboardingWorkspace(props:Parameters<typeof SensorOnboardingContent>[0]){
 const pond=useAdminPond(),permission=usePermissionCheck(),legacy=props.roles.some(role=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(role))
 const full=permission('/gateways/object/configuration','POST',legacy),create=permission('/sensors','POST',legacy),initial=permission('/sensor-initializations','POST',false)
 const requested=new URLSearchParams(window.location.search).get('initial')==='true'
 if(adminApi.mode==='api'&&(requested||create&&!full))return initial?<SensorInitialOnboarding key={pond?.scopeKey??props.station?.id??'none'} station={props.station} gateways={props.gateways} onInventory={props.onInventory}/>:<p className="boundary-note">当前账号无法使用新探头首次接入服务</p>
 return <SensorOnboardingContent key={pond?.scopeKey??props.station?.id??'none'} {...props}/>
}
function SensorOnboardingContent({ station, gateways, metrics, roles, onInventory }: { station?: Station; gateways: Gateway[]; metrics: ProtocolMetric[]; roles: string[]; onInventory?: () => void }) {
  const pondApi=usePondApi()
  const [view, setView] = useState<'task' | 'library'>('task')
  const [step, setStep] = useState(0)
  const [catalog, setCatalog] = useState<Catalog | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [selectedKey, setSelectedKey] = useState('')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [reviewing, setReviewing] = useState(false)
  const [loadingDraft, setLoadingDraft] = useState(false)
  const [gatewayId, setGatewayId] = useState('')
  const [pack, setPack] = useState<Pack | null>(null)
  const [savedAssetId, setSavedAssetId] = useState('')
  const [error, setError] = useState('')
  const [packError, setPackError] = useState('')
  const [loading, setLoading] = useState(false)
  const scope = useRef(0)
  const request = useRef(0)
  const permission = usePermissionCheck()
  const canEdit = adminApi.mode === 'api' && permission('/sensor-model-templates/drafts', 'POST', roles.some(r => ['PLATFORM_SUPER_ADMIN', 'ORG_ADMIN', 'STATION_OPERATOR'].includes(r)))
  const canConfigure=adminApi.mode==='api'&&pondApi.context?.canWrite===true&&permission('/gateways/object/configuration','POST',roles.some(r=>['PLATFORM_SUPER_ADMIN','ORG_ADMIN','STATION_OPERATOR'].includes(r)))
  const choices = gateways.filter(g => g.id && g.stationCode === station?.code)
  const published = catalog?.published.filter(m => m.organization_id === station?.organizationId) ?? []
  const selected = published.find(m => modelKey(m) === selectedKey)
  useEffect(() => {
    scope.current++; request.current++; setStep(0); setDraft(null); setReviewing(false); setLoadingDraft(false); setSelectedKey(''); setGatewayId(''); setPack(null); setSavedAssetId(''); setCatalog(null); setError(''); setPackError(''); setView('task')
  }, [station?.id, station?.organizationId])
  useEffect(() => {
    let active = true
    if (!station?.organizationId || adminApi.mode !== 'api') return
    void adminApi.read<Catalog>(`/sensor-model-templates?organization_id=${encodeURIComponent(station.organizationId)}`).then(value => { if (active) { setCatalog(value); setError('') } }).catch(() => { if (active) setError('型号库暂时无法读取，请刷新重试。未修改任何采集配置。') })
    return () => { active = false }
  }, [station?.organizationId, refresh])
  useEffect(() => {
    setPack(null); setPackError('')
    if (!gatewayId || !station?.id || step < 2 || adminApi.mode !== 'api') return
    let active = true, inFlight = false
    const load = async () => {
      if (inFlight) return
      inFlight = true; setLoading(true)
      try {
        const path = `/gateways/${encodeURIComponent(gatewayId)}`
        const [snapshot, points, readings, runtime] = await Promise.all([
          pondApi.read<Snapshot>(`${path}/configuration`),
          pondApi.read<Point[]>(`/measurement-points?station_id=${encodeURIComponent(station.id!)}`),
          pondApi.read<Reading[]>(`${path}/channel-telemetry?limit=200`),
          pondApi.read<RuntimeStatus>(`${path}/runtime-status`),
        ])
        const config: unknown = snapshot.payload ? JSON.parse(snapshot.payload) : { node_id: snapshot.node_id, buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
        if (!snapshot.binding_current || !usableConfiguration(config)) throw new Error('CONFIG_SCOPE_CHANGED')
        if (active) { setPack({ snapshot, points, readings, runtime, config }); setPackError('') }
      } catch { if (active) { setPack(null); setPackError('盒子状态暂时无法读取，不能据此判断离线或同步成功。请刷新状态。') } }
      finally { inFlight = false; if (active) setLoading(false) }
    }
    void load()
    // Do not unmount an in-progress installation form during background
    // refresh: unknown writes must retain their asset and idempotency keys.
    const timer = step === 3 ? window.setInterval(() => { void load() }, 10000) : undefined
    return () => { active = false; if (timer !== undefined) clearInterval(timer) }
  }, [gatewayId, station?.id, step, refresh])
  const openDraft = async (draftId: string) => {
    const generation = scope.current, current = ++request.current
    setLoadingDraft(true); setError(''); setReviewing(false); setStep(1)
    try {
      const value = await adminApi.read<Draft>(`/sensor-model-templates/drafts/${encodeURIComponent(draftId)}`)
      if (generation !== scope.current || current !== request.current) return
      if (value.organization_id !== station?.organizationId || value.status !== 'DRAFT') throw new Error('DRAFT_SCOPE_CHANGED')
      setDraft(value); setReviewing(true); setRefresh(v => v + 1)
    } catch { if (generation === scope.current && current === request.current) setError('草稿暂时无法打开。原文件和已生成草稿仍保留，可在型号与资料库中重试。') }
    finally { if (generation === scope.current && current === request.current) setLoadingDraft(false) }
  }
  const install = (key: string) => { if(!canConfigure){setError('请先选择已启用的塘口，再接入传感器。型号资料已保留。');return} setSelectedKey(key); setStep(2); setReviewing(false); setSavedAssetId(''); if (choices.length === 1) setGatewayId(choices[0].id!); setRefresh(v => v + 1) }
  const gateway = choices.find(g => g.id === gatewayId)
  const device = pack?.config.devices.find(d => d.asset_id === savedAssetId && `${d.template.template_id}:${d.template.version}` === selectedKey)
  const channels = device?.enabled ? device.channels.filter(c => c.enabled) : []
  const rows = pack && device ? channels.map(channel => ({ channel, output: device.template.outputs.find(o => o.channel_key === channel.channel_key), reading: onboardingReading(pack, device, channel), runtime: pack.runtime.channels?.find(r => r.channel_id === channel.channel_id) })) : []
  const complete = rows.length > 0 && rows.every(r => r.reading)
  const synchronized = pack && pack.snapshot.reported_revision === pack.snapshot.desired_revision && ['APPLIED', 'APPLIED_WITH_WARNINGS'].includes(pack.snapshot.sync_status)
  const title = loadingDraft ? '正在打开本次识别草稿…' : step === 0 ? '你要接入哪只探头？' : step === 1 ? '先确认系统读对了什么' : step === 2 ? '告诉盒子从哪里读取' : complete ? '已收到这只探头的新数据' : '配置已保存，正在核对设备和数据'
  return <section className="page-section collection-workspace sensor-onboarding">
    <header className="page-title"><div><h1>接入新传感器</h1><p>{station?.name ?? '请先选择基地'} · 不需要为受支持型号重新编写盒子程序。</p></div>{onInventory && <button className="secondary" onClick={onInventory}>查看已有传感器</button>}</header>
    <div className="onboarding-tabs" role="tablist" aria-label="传感器接入工作区"><button role="tab" aria-selected={view === 'task'} onClick={() => setView('task')}>当前接入任务</button><button role="tab" aria-selected={view === 'library'} disabled={reviewing || loadingDraft} onClick={() => setView('library')}>型号与资料库</button></div>
    {view === 'library' ? <SensorTemplateWorkspace station={station} gateways={gateways} metrics={metrics} roles={roles} onConfigure={key => { setView('task'); install(key) }} /> : <>
      <ol className="onboarding-steps" aria-label="接入进度">{steps.map((label, index) => <li key={label} aria-current={step === index ? 'step' : undefined} data-complete={index < step}><span>{index < step ? '✓' : index + 1}</span>{label}</li>)}</ol>
      {!canConfigure && <p className="boundary-note">当前账号不能发布或修改采集配置。请由基地操作员或管理员完成接入。</p>}
      {error && <p role="alert" className="form-error">{error}<button className="text-button" onClick={() => setRefresh(v => v + 1)}>刷新型号库</button></p>}
      <div className="onboarding-task-head"><h2>{title}</h2>{step > 1 && <p>当前型号：{selected?.model_name ?? '正在读取型号…'}{gateway ? ` · ${gateway.name || gateway.code}` : ''}</p>}</div>
      {step === 0 && <div className="onboarding-start">
        {station?.organizationId && <SensorDocumentUploader taskMode organizationId={station.organizationId} canEdit={canEdit} onParsed={result => { void openDraft(result.draft_id) }} onDraft={draftId => { void openDraft(draftId) }} />}
        <section className="onboarding-known"><h2>已有这个型号</h2><p>从已审核型号开始，跳过重复上传和协议整理。</p><label>选择已发布型号<select value={selectedKey} disabled={!catalog} onChange={e => setSelectedKey(e.target.value)}><option value="">{catalog ? '请选择型号' : '正在读取型号库…'}</option>{published.map(model => <option key={modelKey(model)} value={modelKey(model)}>{model.model_name}（版本 {model.template.version}）</option>)}</select></label>{selected && <p>可采集：{selected.template.outputs.map(o => `${metrics.find(m => Number(m.code) === o.metric_code)?.name ?? o.channel_key}（${o.unit}）`).join('、')}</p>}<button className="primary" disabled={!canConfigure || !selected} onClick={() => install(selectedKey)}>使用这个型号接入</button></section>
        {!!catalog?.drafts.some(d => d.organization_id === station?.organizationId && d.status === 'DRAFT') && <details className="onboarding-resume"><summary>继续一份未完成的草稿</summary>{catalog.drafts.filter(d => d.organization_id === station?.organizationId && d.status === 'DRAFT').map(d => <div key={d.draft_id}><span>{d.model_name || '型号待确认'} · 待核对 {d.unresolved_issues.length} 项</span><button className="secondary" disabled={!canEdit} onClick={() => { void openDraft(d.draft_id) }}>继续核对</button></div>)}</details>}
      </div>}
      {step === 1 && reviewing && station?.organizationId && <TemplateEditor inline key={draft?.draft_id ?? 'manual'} organizationId={station.organizationId} gateways={choices} metrics={metrics} draft={draft ?? undefined} onClose={() => { setReviewing(false); setStep(0) }} onDone={() => { setReviewing(false); setStep(0); setRefresh(v => v + 1) }} onPublished={install} />}
      {step === 1 && !reviewing && !loadingDraft && <button className="secondary" onClick={() => setStep(0)}>返回说明书与型号选择</button>}
      {step === 2 && <>
        <label className="onboarding-gateway">选择探头连接的盒子<select value={gatewayId} disabled={!canConfigure} onChange={e => setGatewayId(e.target.value)}><option value="">请选择盒子</option>{choices.map(g => <option key={g.id} value={g.id}>{g.name || g.code}</option>)}</select></label>
        {!choices.length && <p className="boundary-note">当前塘口没有已登记盒子。请先完成“新增网关接入”，再接入探头。</p>}
        {loading && !pack && <p role="status">正在读取盒子配置…</p>}{packError && <p role="alert">{packError}<button className="secondary" onClick={() => setRefresh(v => v + 1)}>刷新状态</button></p>}
        {pack && station?.id && selected && <CollectionEditor inline key={`${gatewayId}:${selectedKey}`} edit={{ configuration: pack.config, revision: pack.snapshot.desired_revision }} gatewayId={gatewayId} stationId={station.id} models={[selected]} points={pack.points} metrics={metrics} preferredTemplateKey={selectedKey} onClose={() => { setStep(0); setGatewayId('') }} onSaved={assetId => { setSavedAssetId(assetId); setStep(3); setRefresh(v => v + 1) }} />}
        <details className="onboarding-maintenance"><summary>地址冲突？单探头改地址属于硬件维护</summary><p>上面的实际地址只告诉盒子去读哪里，不会改写探头。需改地址时，进入“传感器采集配置”的“硬件地址维护”，按要求断开其他探头。不要在多探头同地址时执行。</p></details>
      </>}
      {step === 3 && <>
        {packError && <p role="alert">{packError}</p>}
        <div className="onboarding-checks" role="status"><p><strong>后台配置</strong>已保存，不等于设备已生效。</p><p><strong>设备同步</strong>{pack ? synchronized ? `设备已确认版本 ${pack.snapshot.reported_revision}` : `等待设备确认：目标 ${pack.snapshot.desired_revision} / 实际 ${pack.snapshot.reported_revision ?? '尚未回报'}` : '正在核对设备回执…'}</p><p><strong>数据库读数</strong>{complete ? `${rows.length} 个启用指标已收到当前配置的新读数。` : '等待当前探头、当前绑定的新数据；旧读数不会当作接入成功。'}</p></div>
        {!!rows.length && <div className="table-frame"><table><thead><tr><th>指标</th><th>最新读数</th><th>采样时间 / 状态</th></tr></thead><tbody>{rows.map(row => <tr key={row.channel.channel_id}><td>{metrics.find(m => Number(m.code) === row.output?.metric_code)?.name ?? row.output?.channel_key}</td><td>{row.reading ? `${number(row.reading.value)} ${row.reading.unit}` : '尚无新读数'}</td><td>{row.reading ? <>{new Date(row.reading.observed_at_ms).toLocaleString()}<small className="asset-code">质量：{row.reading.quality === 'SUSPECT' ? '存疑' : row.reading.quality === 'GOOD' ? '合格' : '待核验'} · 标定：{Object.hasOwn(calibrationStatusText, row.reading.calibration_state) ? calibrationStatusText[row.reading.calibration_state] : '待核对'}</small></> : row.runtime?.error_code ? `${readStatusText[row.runtime.status === 'TIMEOUT' ? 'TIMEOUT' : 'READ_ERROR']}，请检查供电、接线和实际地址` : (row.runtime?.status === 'TIMEOUT' ? '读取超时，请检查供电、接线和实际地址' : '等待采样')}</td></tr>)}</tbody></table></div>}
        <p className="help">每 10 秒刷新同步与入库状态。接入成功不代表完成现场标定，也不会自动允许设备控制。</p>
        <div className="mutation-footer"><button className="secondary" onClick={() => setRefresh(v => v + 1)} disabled={loading}>{loading ? '正在刷新…' : '刷新状态'}</button>{complete && station?.id && <a className="primary onboarding-screen-link" href={`/screens/base/${encodeURIComponent(station.id)}`} target="_blank" rel="noreferrer">查看基地大屏</a>}{complete && <button className="secondary" onClick={() => { setStep(0); setDraft(null); setSelectedKey(''); setGatewayId(''); setSavedAssetId('') }}>接入下一只探头</button>}</div>
      </>}
    </>}
  </section>
}
