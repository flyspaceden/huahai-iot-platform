import { lazy, Suspense, useEffect, useState, type ReactNode } from 'react'
import ScreenMap, { type MappedStation } from './ScreenMap'
import ScreenCapabilities from './ScreenCapabilities'
import PlatformTelemetry, { type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'
import CommandDiseasePreview from './CommandDiseasePreview'
import './platform-command.css'
import { KnowledgeWorkspace } from './PathogenKnowledge'
import { FeedKnowledgeWorkspace } from './AquaticFeedKnowledge'
import WaterMonitorWorkbench, { useWaterMonitor } from './WaterMonitor'
import RemoteSensingDialog, { useRemoteCatalog } from './RemoteSensing'
import AerationAdviceCard, { validAerationAdvice } from './AerationAdviceCard'
import { ScreenAlertOverview, ScreenDetailDialog, ScreenSensorOverview } from './CommandScreenPanels'
import './command-viewport.css'

const ScreenLunarCalendar = lazy(() => import('./ScreenLunarCalendar'))
export type ScreenRow = Record<string, unknown>
export type CommandConfig = { title?: string; company_name?: string; footer?: string; theme?: string; font_size?: string; layout?: string; modules?: string[]; refresh_seconds?: number; trend_hours?: number; channel_refs?: PlatformChannel[] }
export type CommandSnapshot = { revision_id?: string; observations?: ScreenRow[]; alerts?: ScreenRow[]; inspections?: ScreenRow[]; advice?: ScreenRow[]; devices?: ScreenRow[]; module_status?: Record<string,string>; retrieved_at?: string; truth_label?: string }
export type CommandData = { demo?: boolean; slug: string; boot: { revision: { revision_id: string; config?: CommandConfig } }; snapshot: CommandSnapshot; metrics: PlatformMetric[]; channels: PlatformChannel[] }
const clock = (date = new Date()) => new Intl.DateTimeFormat('zh-CN', { timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false }).format(date)
const text = (value: unknown, fallback = '未提供') => typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
function Panel({ eyebrow, title, children, extra, className = '' }: { eyebrow: string; title: string; children: ReactNode; extra?: ReactNode; className?: string }) {
  return <section className={'command-panel ' + className}><header><div><span>{eyebrow}</span><h2>{title}</h2></div>{extra}</header><div className="command-panel-body">{children}</div></section>
}

export default function CommandScreen({ scope, title, stations, selectedId, onSelect, data, unavailable = '', navigation, stats, footer, config, preview = false, capabilitySnapshot, capabilityPending = false, capabilityError = false }: { scope: 'platform'|'company'|'base'; title: string; stations: MappedStation[]; selectedId: string; onSelect?: (id:string)=>void; data: CommandData|null; unavailable?: string; navigation?: ReactNode; stats?: ReactNode; footer?: ReactNode; config?: CommandConfig; preview?: boolean; capabilitySnapshot?: CommandSnapshot | null; capabilityPending?: boolean; capabilityError?: boolean }) {
  const display = useScreenDisplay()
  const [now,setNow] = useState(() => new Date())
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date()),1000);return()=>clearInterval(timer)},[])
  const selected = stations.find(station=>station.station_id===selectedId)
  const remotePath = scope === 'base' ? '/screens/' + encodeURIComponent(data?.slug || '') + '/remote-sensing' : '/remote-sensing'
  const remoteCatalog = useRemoteCatalog(!preview && (scope !== 'base' || Boolean(data?.slug)), scope + ':' + stations.map(station => station.station_id).sort().join(','), remotePath)
  const remote = remoteCatalog.items.find(item => item.station_id === selectedId)
  const remoteJob = remoteCatalog.jobs.find(item=>item.station_id===selectedId)
  const [remoteOpen, setRemoteOpen] = useState(false)
  const [remoteAreaId, setRemoteAreaId] = useState('')
  const remoteStation = remoteOpen ? selected : undefined
  const remoteArea = remoteCatalog.items.find(item => item.dataset_id === remoteAreaId && !item.station_id)
  const openRemote = () => { setRemoteAreaId(''); setRemoteOpen(true) }
  const openRemoteArea = (id: string) => { setRemoteOpen(false); setRemoteAreaId(id) }
  const remoteStationIds = new Set(remoteCatalog.items.flatMap(item => item.station_id ? [item.station_id] : []))
  const companyWebsite = selected?.station_id === '8a8f96a4-ca51-409a-8ac2-418db39b3785'
  const knowledgeDevice = !preview && selected?.source_type === 'DEVICE'
  const waterMonitor = useWaterMonitor(selected?.station_id, knowledgeDevice)
  const marketEntry = <a className="command-market-link" href="https://market.huahainongke.com/" target="_blank" rel="noopener noreferrer" aria-label="AI农贸市场（新标签打开）">AI农贸市场<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>
  type Detail = 'capabilities' | 'knowledge' | 'alerts' | 'advice' | 'telemetry' | 'inspections'
  const [detailState, setDetailState] = useState<{stationId: string; name: Detail} | null>(null)
  const detail = detailState?.stationId === selectedId ? detailState.name : null
  const openDetail = (name: Detail) => setDetailState({stationId: selectedId, name})
  const [knowledgeTab, setKnowledgeTab] = useState<'pathogens' | 'feed'>('pathogens')
  const [adviceTab, setAdviceTab] = useState<'aeration' | 'feeding'>('aeration')
  const water = waterMonitor.snapshot?.station_id === selectedId ? waterMonitor.snapshot : null
  const detailTitles = {capabilities:'基地感知能力',knowledge:'农事知识库',alerts:'预警与处置',advice:'增氧／投喂建议',telemetry:'传感器数据与历史趋势',inspections:'品质与安全检测'}
  const snapshot = data?.snapshot
  const status = snapshot?.module_status ?? {}
  const observations = snapshot?.observations ?? []
  const sensing = capabilitySnapshot === undefined ? snapshot : capabilitySnapshot
  const moduleMessage = (module:string, empty:string) => unavailable || (config?.modules && !config.modules.includes(module) || status[module]==='DISABLED' ? '本基地未启用此栏目' : status[module]==='PARTIAL_UNAVAILABLE' ? '部分观测暂不可用；以下仅展示成功读取的数据。' : status[module]==='UNAVAILABLE' ? '数据暂不可用，请稍后重试' : empty)
  return <main className={`screens-main platform-command command-single-viewport ${preview?'screen-preview':''} command-scope-${scope} appearance-${display.appearance} command-theme-${config?.theme ?? 'forest'} command-font-${config?.font_size ?? 'normal'} command-layout-${config?.layout ?? 'standard'}`}>
    <header className={`command-brandbar${companyWebsite ? ' has-company-website' : ''}`}><div className="command-brand"><svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="21"/><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14"/></svg><div><p>{config?.company_name || '华海农科'} <span>{scope==='platform'?'平台总屏':scope==='company'?'公司大屏':preview?'草稿预览 · 尚未发布':'独立基地大屏'}</span></p><h1>{title}</h1></div></div>{scope !== 'platform' && <div className="command-context"><span>当前查看</span><strong>{selected?.station_name ?? '授权基地网络'}</strong>{marketEntry}</div>}<div className="command-outbound-links">{scope === 'platform' && marketEntry}{companyWebsite && <a className="command-company-website" href="https://flyspaceden.github.io/nm-ai/" target="_blank" rel="noopener noreferrer">进入公司网站<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>}<a className="command-aimai-link" href="https://ai-maimai.com/explore?from=iot-screen" target="_blank" rel="noopener noreferrer" aria-label="爱买买（新标签打开）">爱买买<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a></div><div className="command-clock"><div className="command-clock-readout"><div className="command-clock-time"><span>北京时间</span><time>{clock(now)}</time></div><Suspense fallback={<span className="screen-lunar-loading">农历加载中…</span>}><ScreenLunarCalendar now={now}/></Suspense></div>{!preview&&<ScreenDisplayControls fullscreen={display.fullscreen} appearance={display.appearance} onFullscreen={()=>{void display.toggleFullscreen()}} onAppearance={display.toggleAppearance}/>}</div></header>
    {navigation && <nav className="command-navigation" aria-label="大屏范围导航">{navigation}</nav>}
    {(remoteStation || remoteArea) && <RemoteSensingDialog key={remoteStation?.station_id || remoteAreaId} summary={remoteArea || remote} job={remoteArea ? undefined : remoteJob} stationName={remoteStation?.station_name || remoteArea?.name || '区域遥感'} unavailable={remoteCatalog.status==='error'?'遥感服务暂不可用，请稍后重试。':undefined} onClose={()=>{setRemoteOpen(false);setRemoteAreaId('')}}/>}
    {stats}
    {data?.demo && <p className="command-demo-notice" role="status">DEMO 演示模式：当前基地暂无可展示的采集读数，指标及曲线为演示生成，不代表现场测量。{selected?.published_revision_id ? '告警与检测栏目保留实际记录。' : '独立基地屏尚未发布。'}</p>}
    <div className="command-display-grid">
      <div className="command-map-and-sensors">
        <Panel eyebrow="基地网络" title="中国AI农业基地运营地图" className="command-map-panel" extra={scope !== 'base' ? <label className="command-base-select">选择基地<select aria-label="选择基地" value={selectedId} onChange={event => onSelect?.(event.target.value)}>{stations.map(station => <option key={station.station_id} value={station.station_id}>{station.station_name}{station.published_revision_id ? '' : station.station_id === selectedId && data?.demo ? ' · DEMO' : ' · 待发布'}</option>)}</select></label> : <small>全国底图 · 仅本站</small>}>
          <ScreenMap stations={stations} scope={scope} selectedStationId={selectedId} onSelect={onSelect} remoteStationIds={remoteStationIds} remotePendingStationIds={new Set(remoteCatalog.jobs.map(job=>job.station_id))} onOpenRemote={openRemote} remoteAreas={scope==='platform'?remoteCatalog.items.filter(item=>!item.station_id):[]} onOpenRemoteArea={openRemoteArea}/>
        </Panel>
        <ScreenSensorOverview key={selectedId} observations={!config || config.modules?.includes('metrics') !== false ? observations : []} metrics={data?.metrics ?? []} channels={data?.channels ?? []} message={unavailable || moduleMessage('metrics', '当前基地暂无观测')} onDetails={() => openDetail('telemetry')}/>
      </div>
      <ScreenAlertOverview snapshot={snapshot} water={water} readError={waterMonitor.error} unavailable={unavailable} onDetails={() => openDetail('alerts')}/>
    </div>
    <nav className="command-module-dock" aria-label="大屏模块">
      <button type="button" onClick={() => openDetail('capabilities')}><span aria-hidden="true">◎</span>基地感知能力</button>
      <button type="button" onClick={() => openDetail('knowledge')}><span aria-hidden="true">▤</span>农事知识库</button>
      <button type="button" onClick={() => openDetail('alerts')}><span aria-hidden="true">△</span>病害预警</button>
      <button type="button" onClick={() => openDetail('advice')}><span aria-hidden="true">≋</span>增氧／投喂建议</button>
      <button type="button" onClick={() => openDetail('inspections')}><span aria-hidden="true">◇</span>品质与安全检测</button>
    </nav>
    {detail && <ScreenDetailDialog key={selectedId + detail} title={detailTitles[detail]} onClose={() => setDetailState(null)} knowledge={detail === 'knowledge'}>
      {detail === 'capabilities' && <ScreenCapabilities compact key={selectedId} observations={sensing?.observations ?? []} metrics={data?.metrics} status={sensing?.module_status?.metrics} unavailableReason={sensing ? undefined : unavailable || undefined} loading={capabilityPending} refreshError={capabilityError} remote={remote} remoteJob={remoteJob} remoteStatus={remoteCatalog.status} onOpenRemote={openRemote}/>}
      {detail === 'knowledge' && <><div className="command-detail-tabs" role="group" aria-label="知识库分类"><button aria-pressed={knowledgeTab === 'pathogens'} onClick={() => setKnowledgeTab('pathogens')}>病菌／病毒／寄生虫</button><button aria-pressed={knowledgeTab === 'feed'} onClick={() => setKnowledgeTab('feed')}>水产饲料营养</button></div>{knowledgeTab === 'pathogens' ? <KnowledgeWorkspace stationId={selected?.station_id} stationName={selected?.station_name ?? '未选择基地'} assessment={water?.knowledge_assessment} error={waterMonitor.error} deviceSource={knowledgeDevice} onRefresh={waterMonitor.refresh}/> : <FeedKnowledgeWorkspace stationName={selected?.station_name ?? '未选择基地'}/>}</>}
      {detail === 'advice' && <><div className="command-detail-tabs" role="group" aria-label="建议分类"><button aria-pressed={adviceTab === 'aeration'} onClick={() => setAdviceTab('aeration')}>增氧建议</button><button aria-pressed={adviceTab === 'feeding'} onClick={() => setAdviceTab('feeding')}>投喂建议</button></div>{adviceTab === 'aeration' ? !preview && knowledgeDevice && selected && validAerationAdvice(water?.aeration_advice, selected.station_id) ? <AerationAdviceCard value={water?.aeration_advice} stationId={selected.station_id} now={now} readError={Boolean(waterMonitor.error)}/> : <p className="command-empty">{waterMonitor.error ? '增氧数据读取失败，请稍后重试。' : '当前基地暂无有效增氧预测。'}</p> : <div className="command-feeding"><h3>投喂建议</h3><p>投喂数据尚未接入此大屏</p><p>暂无可展示的建议或设备回执。</p></div>}</>}
      {detail === 'alerts' && <><div className="command-record-list">{snapshot?.alerts?.length ? snapshot.alerts.map((row, index) => <article key={text(row.alert_id, String(index))}><strong>{text(row.title, text(row.message, '基地告警'))}</strong><p>{text(row.message, '')}</p><p>{text(row.severity)} · {text(row.status)}</p></article>) : <p className="command-empty">{moduleMessage('alerts', '当前无待处置告警')}</p>}</div>{knowledgeDevice && selected && <WaterMonitorWorkbench stationId={selected.station_id} snapshot={water} error={waterMonitor.error} refresh={waterMonitor.refresh} roles={['VIEWER']}/>}<CommandDiseasePreview waterMonitor={{...waterMonitor, snapshot: water}} key={selectedId} stationId={selected?.station_id} enabled={!preview} deviceSource={selected?.source_type === 'DEVICE'}/></>}
      {detail === 'telemetry' && <PlatformTelemetry key={selectedId} slug={data?.slug} revision={data?.boot.revision.revision_id} observations={observations} metrics={data?.metrics ?? []} channels={data?.channels ?? []} trendEnabled={Boolean(config?.modules?.includes('trends'))} hours={config?.trend_hours ?? 6} showMetrics={!config || config.modules?.includes('metrics') !== false} demoStationId={data?.demo ? selected?.station_id : undefined} devices={snapshot?.devices ?? []} showDevices={scope === 'base' && Boolean(config?.modules?.includes('devices'))} notice={status.metrics === 'PARTIAL_UNAVAILABLE' ? moduleMessage('metrics', '') : undefined} message={unavailable || moduleMessage('metrics', '当前基地暂无观测')}/>}
      {detail === 'inspections' && <><div className="command-record-list">{snapshot?.inspections?.length ? snapshot.inspections.map((row, index) => <article key={text(row.inspection_id, String(index))}><strong>检测批次 {text(row.batch_id)}</strong><p>{({PASS:'检测通过',FAIL:'检测未通过',INCONCLUSIVE:'结论待定'} as Record<string,string>)[text(row.status)] ?? text(row.status)}</p></article>) : <p className="command-empty">{moduleMessage('inspections', '暂无已完成检测记录')}</p>}</div><div className="command-tags">{['病毒病菌', '动物 DNA', '植物 DNA', '无抗', '药残'].map(label => <span key={label}>{label}</span>)}</div><small>检测方向展示，不代表已取得对应检测结果</small></>}
    </ScreenDetailDialog>}

    <footer className="command-footer">{footer ?? <><span>{config?.footer}</span><span>仅展示当前基地获授权数据</span></>}</footer>
  </main>
}
