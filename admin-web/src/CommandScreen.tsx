import { lazy, Suspense, useCallback, useContext, useEffect, useState, type ReactNode } from 'react'
import { PermissionContext } from './PermissionContext'
import { companyFunctionAccess } from './functionPermissions'
import ScreenMap, { type MappedStation } from './ScreenMap'
import ScreenCapabilities from './ScreenCapabilities'
import PlatformTelemetry, { type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'
import CommandDiseasePreview from './CommandDiseasePreview'
import './platform-command.css'
import PathogenKnowledge from './PathogenKnowledge'
import AquaticFeedKnowledge from './AquaticFeedKnowledge'
import { useWaterMonitor } from './WaterMonitor'
import RemoteSensingDialog, { useRemoteCatalog } from './RemoteSensing'
import PondAlertCenter from './PondAlertCenter'
import AlertDrillView, { localAlertDrillRun } from './AlertDrillView'
import { FarmClient } from './api/farm'
import { request } from './api/http'
import type { PondAlertPage } from './pondAlertTypes'
import AerationAdviceCard from './AerationAdviceCard'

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

function CommandScreenContent({ scope, title, stations, selectedId, onSelect, data, unavailable = '', navigation, stats, footer, config, preview = false, capabilitySnapshot, capabilityPending = false, capabilityError = false }: { scope: 'platform'|'company'|'base'; title: string; stations: MappedStation[]; selectedId: string; onSelect?: (id:string)=>void; data: CommandData|null; unavailable?: string; navigation?: ReactNode; stats?: ReactNode; footer?: ReactNode; config?: CommandConfig; preview?: boolean; capabilitySnapshot?: CommandSnapshot | null; capabilityPending?: boolean; capabilityError?: boolean }) {
  const display = useScreenDisplay()
  const [now,setNow] = useState(() => new Date())
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date()),1000);return()=>clearInterval(timer)},[])
  const selected = stations.find(station=>station.station_id===selectedId)
  const inheritedAccess = useContext(PermissionContext)
  const access = selected?.organization_id ? companyFunctionAccess(inheritedAccess, selected.organization_id) : inheritedAccess?.organization_permissions ? { ...inheritedAccess, effective_permissions: [] } : inheritedAccess
  const [pondClient] = useState(() => new FarmClient())
  const pondCompany = scope === 'platform' ? '' : selected?.organization_id ?? access?.organization_id ?? ''
  const pondStation = scope === 'platform' ? '' : selectedId
  const readPondAlerts = useCallback((query: URLSearchParams, signal: AbortSignal) => {
    const params = new URLSearchParams(query); if (pondCompany) params.set('organization_id', pondCompany); if (pondStation) params.set('station_id', pondStation)
    return request<PondAlertPage>('/screen-overview/pond-alerts?' + params, { signal })
  }, [pondCompany, pondStation])
  const pondEnabled = import.meta.env.VITE_ADMIN_MODE === 'api' && !preview && Boolean(access?.effective_permissions.includes('surface.screen.access')) && (scope === 'platform' || Boolean(pondCompany && pondStation))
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
  const waterMonitor = useWaterMonitor(selected?.station_id, knowledgeDevice, 'screen')
  const marketEntry = <a className="command-market-link" href="https://market.huahainongke.com/" target="_blank" rel="noopener noreferrer" aria-label="AI农贸市场（新标签打开）">AI农贸市场<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>
  const snapshot = data?.snapshot
  const status = snapshot?.module_status ?? {}
  const observations = snapshot?.observations ?? []
  const sensing = capabilitySnapshot === undefined ? snapshot : capabilitySnapshot
  const moduleMessage = (module:string, empty:string) => unavailable || (config?.modules && !config.modules.includes(module) || status[module]==='DISABLED' ? '本基地未启用此栏目' : status[module]==='PARTIAL_UNAVAILABLE' ? '部分观测暂不可用；以下仅展示成功读取的数据。' : status[module]==='UNAVAILABLE' ? '数据暂不可用，请稍后重试' : empty)
  return <PermissionContext.Provider value={access}><main className={`screens-main platform-command ${preview?'screen-preview':''} command-scope-${scope} appearance-${display.appearance} command-theme-${config?.theme ?? 'forest'} command-font-${config?.font_size ?? 'normal'} command-layout-${config?.layout ?? 'standard'}`}>
    <header className={`command-brandbar${companyWebsite ? ' has-company-website' : ''}`}><div className="command-brand"><svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="21"/><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14"/></svg><div><p>{config?.company_name || '华海农科'} <span>{scope==='platform'?'平台总屏':scope==='company'?'公司大屏':preview?'草稿预览 · 尚未发布':'独立基地大屏'}</span></p><h1>{title}</h1></div></div>{scope !== 'platform' && <div className="command-context"><span>当前查看</span><strong>{selected?.station_name ?? '授权基地网络'}</strong>{marketEntry}</div>}<div className="command-outbound-links">{scope === 'platform' && marketEntry}{companyWebsite && <a className="command-company-website" href="https://flyspaceden.github.io/nm-ai/" target="_blank" rel="noopener noreferrer">进入公司网站<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>}<a className="command-aimai-link" href="https://ai-maimai.com/explore?from=iot-screen" target="_blank" rel="noopener noreferrer" aria-label="爱买买（新标签打开）">爱买买<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a></div><div className="command-clock"><div className="command-clock-readout"><div className="command-clock-time"><span>北京时间</span><time>{clock(now)}</time></div><Suspense fallback={<span className="screen-lunar-loading">农历加载中…</span>}><ScreenLunarCalendar now={now}/></Suspense></div>{!preview&&<ScreenDisplayControls fullscreen={display.fullscreen} appearance={display.appearance} onFullscreen={()=>{void display.toggleFullscreen()}} onAppearance={display.toggleAppearance}/>}</div></header>
    {navigation && <nav className="command-navigation" aria-label="大屏范围导航">{navigation}</nav>}
    {(remoteStation || remoteArea) && <RemoteSensingDialog key={remoteStation?.station_id || remoteAreaId} summary={remoteArea || remote} job={remoteArea ? undefined : remoteJob} stationName={remoteStation?.station_name || remoteArea?.name || '区域遥感'} unavailable={remoteCatalog.status==='error'?'遥感服务暂不可用，请稍后重试。':undefined} onClose={()=>{setRemoteOpen(false);setRemoteAreaId('')}}/>}
    {stats}
    {data?.demo && <p className="command-demo-notice" role="status">DEMO 演示模式：当前基地暂无可展示的采集读数，指标及曲线为演示生成，不代表现场测量。{selected?.published_revision_id ? '告警与检测栏目保留实际记录。' : '独立基地屏尚未发布。'}</p>}
      <div className="command-columns">
        <div className="command-column command-left"><Panel eyebrow="感知覆盖" title="当前基地感知能力"><ScreenCapabilities compact key={selected?.station_id ?? 'none'} observations={sensing?.observations ?? []} metrics={data?.metrics} status={sensing?.module_status?.metrics} unavailableReason={sensing ? undefined : unavailable || undefined} loading={capabilityPending} refreshError={capabilityError} remote={remote} remoteJob={remoteJob} remoteStatus={remoteCatalog.status} onOpenRemote={openRemote}/></Panel><Panel eyebrow="批次可信档案" title="品质与安全检测"><div className="command-record-list">{snapshot?.inspections?.length ? snapshot.inspections.slice(0, 4).map((row, index) => <article key={text(row.inspection_id, String(index))}><strong>检测批次 {text(row.batch_id)}</strong><p>{({ PASS: '检测通过', FAIL: '检测未通过', INCONCLUSIVE: '结论待定' } as Record<string, string>)[text(row.status)] ?? text(row.status)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('inspections', '暂无已完成检测记录')}</strong><p>检测建档后展示批次、检测状态与结论。</p></div>}</div><div className="command-tags">{['病毒病菌', '动物 DNA', '植物 DNA', '无抗', '药残'].map(label => <span key={label}>{label}</span>)}</div><small>检测方向展示 · 不代表已取得对应检测结果</small></Panel></div>
        <div className="command-column command-center"><Panel eyebrow="基地网络" title="中国AI农业基地运营地图" className="command-map-panel" extra={scope !== 'base' ? <label className="command-base-select">选择基地<select aria-label="选择基地" value={selectedId} onChange={event => onSelect?.(event.target.value)}>{stations.map(station => <option key={station.station_id} value={station.station_id}>{station.station_name}{station.published_revision_id ? '' : station.station_id===selectedId&&data?.demo ? ' · DEMO' : ' · 待发布'}</option>)}</select></label> : <small>全国底图 · 仅本站</small>}><ScreenMap stations={stations} scope={scope} selectedStationId={selectedId} onSelect={onSelect} remoteStationIds={remoteStationIds} remotePendingStationIds={new Set(remoteCatalog.jobs.map(job=>job.station_id))} onOpenRemote={openRemote} remoteAreas={scope==='platform'?remoteCatalog.items.filter(item=>!item.station_id):[]} onOpenRemoteArea={openRemoteArea}/></Panel><div className={scope==='base'&&config?.modules?.includes('devices')?'command-telemetry-row':'command-telemetry-row command-telemetry-row--solo'}><Panel eyebrow="原始观测" title="当前基地关键指标与趋势" extra={<small>{snapshot?.retrieved_at && Number.isFinite(Date.parse(snapshot.retrieved_at)) ? `读取 ${clock(new Date(snapshot.retrieved_at))}` : `每 ${config?.refresh_seconds ?? 30} 秒核验`} </small>}><PlatformTelemetry key={selected?.slug ?? 'none'} slug={data?.slug} revision={data?.boot.revision.revision_id} observations={observations} metrics={data?.metrics ?? []} channels={data?.channels ?? []} trendEnabled={Boolean(config?.modules?.includes('trends'))} hours={config?.trend_hours ?? 6} showMetrics={!config || config.modules?.includes('metrics') !== false} demoStationId={data?.demo ? selected?.station_id : undefined} devices={snapshot?.devices??[]} showDevices={scope==='base'&&Boolean(config?.modules?.includes('devices'))} notice={status.metrics==='PARTIAL_UNAVAILABLE'?moduleMessage('metrics',''):undefined} message={unavailable || moduleMessage('metrics', '当前基地暂无观测')}/></Panel></div></div>
        <div className="command-column command-right">
          {!preview && knowledgeDevice && selected && <AerationAdviceCard value={waterMonitor.snapshot?.aeration_advice} stationId={selected.station_id} now={now} readError={Boolean(waterMonitor.error)} />}
          {pondEnabled && <Panel eyebrow="基地与塘口" title="塘口实时预警"><PondAlertCenter key={pondCompany + ':' + pondStation} client={pondClient} company={pondCompany} fixedStation={pondStation} allowed compact readPage={readPondAlerts} scopeVersion={JSON.stringify(access)} /></Panel>}
          <Panel eyebrow="病原知识与环境线索" title="病毒病菌／寄生虫知识库">
            <PathogenKnowledge appearance={display.appearance} stationId={selected?.station_id} key={'knowledge-' + (selected?.station_id ?? 'none')} stationName={selected?.station_name ?? '未选择基地'} deviceSource={knowledgeDevice} snapshot={waterMonitor.snapshot?.station_id === selected?.station_id ? waterMonitor.snapshot : null} error={waterMonitor.error} onRefresh={waterMonitor.refresh}/>
          </Panel>
          <Panel eyebrow="营养与投喂依据" title="水产饲料营养知识库">
            <AquaticFeedKnowledge appearance={display.appearance} stationName={selected?.station_name ?? '未选择基地'} key={'feed-' + (selected?.station_id ?? 'none')}/>
          </Panel>
          <Panel eyebrow="当班工作" title="告警与处置">
            <div className="command-record-list">{snapshot?.alerts?.length ? snapshot.alerts.slice(0, 5).map((row, index) => <article key={text(row.alert_id, String(index))}><strong>{text(row.title, text(row.message, '基地告警'))}</strong><p>{text(row.severity)} · {text(row.status)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('alerts', '当前无待处置提醒')}</strong><p>只展示当前基地开放中的告警。</p></div>}</div>

            <CommandDiseasePreview waterMonitor={{...waterMonitor, snapshot: waterMonitor.snapshot?.station_id === selected?.station_id ? waterMonitor.snapshot : null}} key={selected?.station_id ?? 'no-station'} stationId={selected?.station_id} enabled={!preview} deviceSource={selected?.source_type === 'DEVICE'}/>
          </Panel>
          <Panel eyebrow="决策与处置" title="已审核决策建议" extra={<small>仅展示有效建议</small>}><div className="command-record-list">{snapshot?.advice?.length ? snapshot.advice.slice(0, 4).map((row, index) => <article key={text(row.advice_id, String(index))}><strong>{text(row.title)}</strong><p>{text(row.content)}</p></article>) : <div className="command-empty"><span className="command-empty-icon">◇</span><strong>{moduleMessage('advice', '暂无已审核建议')}</strong><p>原始观测独立展示；建议审核通过后才会显示。</p></div>}</div></Panel>
          <Panel eyebrow="智能投喂" title="投喂建议与执行状态"><div className="command-feeding"><span>建议投喂量</span><strong>—</strong><p>投喂数据尚未接入此大屏</p></div><dl className="command-feeding-status"><div><dt>安全校验</dt><dd>暂无可展示记录</dd></div><div><dt>审核状态</dt><dd>暂无可展示记录</dd></div><div><dt>命令状态</dt><dd>待接入</dd></div><div><dt>设备回执</dt><dd>待接入</dd></div></dl></Panel>
        </div>
      </div>

    <footer className="command-footer">{footer ?? <><span>{config?.footer}</span><span>仅展示当前基地获授权数据</span></>}</footer>
  </main></PermissionContext.Provider>
}

export default function CommandScreen(props: Parameters<typeof CommandScreenContent>[0]) {
  const [client] = useState(() => new FarmClient()), runId = localAlertDrillRun()
  if (!runId) return <CommandScreenContent {...props} />
  const company = props.stations.find(station => station.station_id === props.selectedId)?.organization_id ?? ''
  return <AlertDrillView key={company + ':' + runId} client={client} company={company} runId={runId.toLowerCase()} />
}
