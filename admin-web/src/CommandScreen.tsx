import ScreenPondDocuments from './ScreenPondDocuments'
import { parseScreenPondSnapshot } from './screenPondData'
import { lazy, Suspense, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { PermissionContext } from './PermissionContext'
import { companyFunctionAccess } from './functionPermissions'
import ScreenMap, { type MappedStation } from './ScreenMap'
import ScreenCapabilities from './ScreenCapabilities'
import PlatformTelemetry, { type PlatformChannel, type PlatformMetric } from './PlatformTelemetry'
import { ScreenDisplayControls, useScreenDisplay, useShellAppearance } from './ScreenDisplayControls'
import CommandDiseasePreview from './CommandDiseasePreview'
import './screen-tokens.css'
import './platform-command.css'
import { KnowledgeWorkspace } from './PathogenKnowledge'
import { FeedKnowledgeWorkspace } from './AquaticFeedKnowledge'
import { useWaterMonitor } from './WaterMonitor'
import RemoteSensingDialog, { useRemoteCatalog } from './RemoteSensing'
import AerationAdviceCard, { validAerationAdvice } from './AerationAdviceCard'
import { ScreenAlertOverview, ScreenDetailDialog, ScreenSensorOverview } from './CommandScreenPanels'
import { WaterAnalysisDetail, WaterAnalysisPanel, validWaterAnalysis } from './WaterAnalysisPanel'
import './command-viewport.css'
import ScreenAlertDetails from './ScreenAlertDetails'
import PondAlertCenter from './PondAlertCenter'
import ScreenAlertExplanation from './ScreenAlertExplanation'
import AlertDrillView, { localAlertDrillRun } from './AlertDrillView'
import { FarmClient } from './api/farm'
import { request } from './api/http'
import { adminApi } from './api'
import type { AuthenticatedUser } from './types'
export const pondScreenEnabled = (account?: AuthenticatedUser) => adminApi.mode === 'api' && Boolean(account && (account.farmEnabled ?? account.functionAccess))
import { useScreenPond } from './useScreenPond'
import { ScreenPondAdvice,ScreenPondInspections,ScreenPondLegacyAlerts,ScreenPondLegacyReadings } from './ScreenPondLegacyRecords'
import { isFieldUnit, pondName } from './screenPondSelection'
import { fieldSensing } from './screenFieldData'
import ScreenFieldView, { FieldAlertDetails, FieldTrendPanel } from './ScreenFieldView'
import NutrientTrendPanel from './ScreenNutrientTrend'
import type { ScreenAlertWords } from './CommandScreenPanels'
import type { PondAlertPage } from './pondAlertTypes'
import { ScreenCameraPanel } from './screenCameras/ScreenCameraPanel'
import { screenCameraSource } from './screenCameras/screenCameraSource'

const ScreenLunarCalendar = lazy(() => import('./ScreenLunarCalendar'))
export type ScreenRow = Record<string, unknown>
export type CommandConfig = { title?: string; company_name?: string; footer?: string; theme?: string; font_size?: string; layout?: string; modules?: string[]; refresh_seconds?: number; trend_hours?: number; channel_refs?: PlatformChannel[] }
export type CommandSnapshot = {layout_only?:boolean; revision_id?: string; observations?: ScreenRow[]; alerts?: ScreenRow[]; inspections?: ScreenRow[]; advice?: ScreenRow[]; devices?: ScreenRow[]; module_status?: Record<string,string>; retrieved_at?: string; truth_label?: string }
export type CommandData = { demo?: boolean; slug: string; boot: { revision: { revision_id: string; config?: CommandConfig } }; snapshot: CommandSnapshot; metrics: PlatformMetric[]; channels: PlatformChannel[] }
// 选地块时预警块的称呼（不出现“塘”）
const FIELD_ALERT_WORDS: ScreenAlertWords = { current: '本地块', other: '基地其他', otherScope: '本基地其他位置', disabled: '本基地预警栏目未启用', forbidden: '当前无权查看本地块预警' }
// 塘和地块都有、还没选时：紧急预警是整个基地的
const BASE_ALERT_WORDS: ScreenAlertWords = { current: '当前', other: '本基地', otherScope: '本基地' }
const clock = (date = new Date()) => new Intl.DateTimeFormat('zh-CN', { timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false }).format(date)
const text = (value: unknown, fallback = '未提供') => typeof value === 'string' || typeof value === 'number' ? String(value) : fallback
function Panel({ eyebrow, title, children, extra, className = '' }: { eyebrow?: string; title: string; children: ReactNode; extra?: ReactNode; className?: string }) {
  return <section className={'command-panel ' + className}><header><div>{eyebrow&&<span>{eyebrow}</span>}<h2>{title}</h2></div>{extra}</header><div className="command-panel-body">{children}</div></section>
}

function CommandScreenContent({ scope, title, stations, selectedId, onSelect, data, unavailable = '', navigation, stats, footer, config, preview = false, capabilitySnapshot, capabilityPending = false, capabilityError = false, pond }: { pond?: ReturnType<typeof useScreenPond>; account?: AuthenticatedUser; scope: 'platform'|'company'|'base'; title: string; stations: MappedStation[]; selectedId: string; onSelect?: (id:string)=>void; data: CommandData|null; unavailable?: string; navigation?: ReactNode; stats?: ReactNode; footer?: ReactNode; config?: CommandConfig; preview?: boolean; capabilitySnapshot?: CommandSnapshot | null; capabilityPending?: boolean; capabilityError?: boolean }) {
  const display = useScreenDisplay()
  const root = useRef<HTMLElement>(null)
  useShellAppearance(root, display.appearance)
  const [now,setNow] = useState(() => new Date())
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date()),1000);return()=>clearInterval(timer)},[])
  const selected = stations.find(station=>station.station_id===selectedId)
  const inheritedAccess = useContext(PermissionContext)
  const access = selected?.organization_id ? companyFunctionAccess(inheritedAccess, selected.organization_id) : inheritedAccess?.organization_permissions ? { ...inheritedAccess, effective_permissions: [] } : inheritedAccess
  const [pondClient] = useState(() => new FarmClient())
  const pondCompany = pond?.catalog?.organization_id ?? (scope === 'platform' ? '' : selected?.organization_id ?? access?.organization_id ?? '')
  const pondStation = pond ? selectedId : scope === 'platform' ? '' : selectedId
  const readPondAlerts = useCallback((query: URLSearchParams, signal: AbortSignal) => {
    const params = new URLSearchParams(query); if (pondCompany) params.set('organization_id', pondCompany); if (pondStation) params.set('station_id', pondStation)
    return request<PondAlertPage>('/screen-overview/pond-alerts?' + params, { signal })
  }, [pondCompany, pondStation])
  const pondEnabled = import.meta.env.VITE_ADMIN_MODE === 'api' && !preview && Boolean(access?.effective_permissions.includes('surface.screen.access')) && (scope === 'platform' || Boolean(pondCompany && pondStation))
  // 地块画面不读塘口快照，data 一直为空，基地编号改从目录取
  const remoteBase = data?.slug || pond?.catalog?.station_id || ''
  const remotePath = scope === 'base' ? '/screens/' + encodeURIComponent(remoteBase) + '/remote-sensing' : '/remote-sensing'
  const remoteCatalog = useRemoteCatalog(!preview && (scope !== 'base' || Boolean(remoteBase)), scope + ':' + stations.map(station => station.station_id).sort().join(','), remotePath)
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
  const knowledgeDevice = !pond && !preview && selected?.source_type === 'DEVICE' && (scope === 'base' || selected.screen_status === 'ACTIVE')
  const waterMonitor = useWaterMonitor(selected?.station_id, knowledgeDevice, 'screen')
  const marketEntry = <a className="command-market-link" href="https://market.huahainongke.com/" target="_blank" rel="noopener noreferrer" aria-label="AI农贸市场（新标签打开）">AI农贸市场<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>
  type Detail = 'capabilities' | 'knowledge' | 'alerts' | 'advice' | 'telemetry' | 'inspections' | 'water' | 'fieldTrend' | 'nutrientTrend' | 'cameras'
  const [detailState, setDetailState] = useState<{stationId: string; name: Detail; focus?: string} | null>(null)
  const detailKey = selectedId + ':' + (selected?.screen_status ?? '') + ':' + (pond?.scope.epoch ?? '') + ':' + (pond?.catalog?.scope_fingerprint ?? '') + ':' + (pond?.selected ?? '')
  const detail = detailState?.stationId === detailKey ? detailState.name : null
  useEffect(() => setDetailState(previous => previous?.stationId === detailKey ? previous : null), [detailKey])
  const [alertExplanation, setAlertExplanation] = useState<{ context: string; id: string } | null>(null)
  // focus：从主屏读数卡点进“全部指标与趋势”时，详情直接定位到这一项读数
  const openDetail = (name: Detail, focus?: string) => { setAlertExplanation(null); setDetailState({stationId: detailKey, name, focus}) }
  const [pondAdvice, setPondAdvice] = useState<{key:string; value:unknown; error:boolean} | null>(null)
  useEffect(() => {
    if (!pond || !pond.catalog || detail !== 'advice' || !pond.selected || preview || pond.selectedField) return
    const catalog = pond.catalog
    const controller = new AbortController(); let timer: ReturnType<typeof setTimeout> | undefined
    const key = detailKey
    const load = async () => {
      try {
        const result = await request<{unit_id:string; aeration_advice?:unknown; module_status?:Record<string,string>}>('/screens/'+encodeURIComponent(selectedId)+'/ponds/'+encodeURIComponent(pond.selected)+'/snapshot?include_history=false&include_advice=true', {signal:controller.signal})
        parseScreenPondSnapshot(result, catalog, pond.selected)
        if (!controller.signal.aborted) setPondAdvice({key,value:result.aeration_advice,error:result.module_status?.aeration_advice==='UNAVAILABLE'})
      } catch (error) { if (!controller.signal.aborted) { setPondAdvice({key,value:null,error:true}); if (error instanceof Error && error.message === 'SCREEN_POND_SCOPE_CHANGED') pond.invalidate(catalog.scope_fingerprint) } }
      if (!controller.signal.aborted) timer=setTimeout(load,15000)
    }
    void load()
    return () => { controller.abort(); if(timer) clearTimeout(timer) }
  }, [detail, detailKey, selectedId, pond?.selected, pond?.selectedField, preview])
  const currentPondAdvice = pondAdvice?.key === detailKey ? pondAdvice : null
  const [knowledgeTab, setKnowledgeTab] = useState<'pathogens' | 'feed'>('pathogens')
  const [adviceTab, setAdviceTab] = useState<'aeration' | 'feeding'>('aeration')
  const water = waterMonitor.snapshot?.station_id === selectedId ? waterMonitor.snapshot : null
  // 地块画面不读塘口快照，data 一直为空；走势要的大屏编号直接从目录取（和 PondCommandScreen 里 data.slug 同一取法）
  const fieldSlug = pond?.catalog ? String(pond.catalog.screen.slug ?? pond.catalog.station_id) : ''
  const detailTitles = {capabilities:'基地感知能力',knowledge:'农事知识库',alerts:'AI预警与处置',advice:'增氧／投喂建议',telemetry:'传感器数据与历史趋势',inspections:'品质与安全检测',water:'AI 水质分析依据',fieldTrend:'读数走势',nutrientTrend:'土壤养分走势',cameras:'摄像头'}
  const layoutOnly=preview&&data?.snapshot.layout_only===true
  const waterAnalysis = pond?.snapshot?.water_analysis
  const snapshot = data?.snapshot
  const status = snapshot?.module_status ?? {}
  const observations = snapshot?.observations ?? []
  // 选中地块时没有塘口快照，感知能力改用地块快照里的土壤读数和基地气象
  const sensing = pond?.selectedField ? pond.field ? fieldSensing(pond.field) : null : capabilitySnapshot === undefined ? snapshot : capabilitySnapshot
  const screenScope = JSON.stringify([pond?.catalog?.viewer_id ?? '', pond?.catalog?.scope_fingerprint ?? '', selectedId, JSON.stringify(inheritedAccess), pond?.scope.epoch])
  const explanationScope = detailKey + ':' + screenScope
  const explanationId = detail === 'alerts' && alertExplanation?.context === explanationScope ? alertExplanation.id : ''
  useEffect(() => setAlertExplanation(null), [explanationScope])
  const criticalStatus = pond?.critical?.module_status
  // 选中塘口时后端只给其他塘的紧急预警；没选时塘和地块都算，有地块的基地就说“本基地”
  const wholeBase = Boolean(pond && !pond.selected && pond.catalog?.items.some(isFieldUnit))
  const otherPlace = !wholeBase ? { urgent: '其他塘紧急预警', forbidden: '无权查看其他塘预警' } : { urgent: '本基地紧急预警', forbidden: '无权查看本基地预警' }
  const otherAlerts = pond ? {
    items: pond.critical?.items.map(row => ({...row})) ?? [],
    hasMore: pond.critical?.has_more ?? false,
    available: criticalStatus === 'OK' || criticalStatus === 'NO_DATA',
    message: criticalStatus === 'DISABLED' ? '本基地预警栏目未启用' : criticalStatus === 'FORBIDDEN' ? otherPlace.forbidden : pond.criticalError ? otherPlace.urgent + '读取失败' : !pond.catalog ? pond.message : `正在读取${otherPlace.urgent}…`,
  } : undefined
  const alertUnavailable = pond?.snapshotError ? '本塘预警暂不可用' : unavailable
  // 选中地块：中间和右侧换成地块画面；严重预警不排除当前单元，这里去掉本地块自己的（已在本地块预警里）
  const fieldMode = Boolean(pond?.selectedField)
  const fieldUnit = fieldMode ? pond?.catalog?.items.find(item => item.unit_id === pond.selected) : undefined
  const fieldOthers = fieldMode && pond ? (pond.critical?.items ?? []).filter(row => row.unit_id !== pond.selected) : []
  const fieldOthersMessage = criticalStatus === 'DISABLED' ? '本基地预警栏目未启用' : criticalStatus === 'FORBIDDEN' ? '无权查看本基地其他紧急预警' : pond?.criticalError ? '本基地其他紧急预警读取失败' : criticalStatus ? '本基地其他位置暂无紧急预警' : '正在读取本基地其他紧急预警…'
  const fieldOtherAlerts = fieldMode && pond ? { items: fieldOthers.map(row => ({...row})), hasMore: pond.critical?.has_more ?? false, available: criticalStatus === 'OK' || criticalStatus === 'NO_DATA', message: !pond.catalog ? pond.message : fieldOthersMessage } : undefined
  const unitKinds = pond?.catalog ? { ponds: pond.catalog.items.some(item => !isFieldUnit(item)), fields: pond.catalog.items.some(isFieldUnit) } : { ponds: true, fields: false }
  const unitWord = !unitKinds.fields ? '塘口' : unitKinds.ponds ? '塘口或地块' : '地块'
  // 遥感弹窗写“地块识别”：看的是当前基地，且基地只有地块，或者塘和地块都有时正选着地块
  // 目录刷新失败时会暂时清空，同一基地沿用上次确认的类型，弹窗不跳回塘面内容
  const catalogBase = pond?.catalog?.station_id
  const lastFieldView = useRef({ base: '', field: false })
  if (catalogBase) lastFieldView.current = { base: catalogBase, field: unitKinds.fields && (!unitKinds.ponds || fieldMode) }
  const fieldView = lastFieldView.current.field && lastFieldView.current.base === selectedId
  const remoteField = fieldView && remoteStation?.station_id === selectedId
  // 摄像头：只列有在用相机的地块；读取方式按基地固定，大屏定时刷新时面板不重读
  const cameraStation = pond?.catalog?.station_id ?? ''
  const cameraSource = useMemo(() => cameraStation ? screenCameraSource(cameraStation) : null, [cameraStation])
  const cameraItems = pond?.catalog?.items
  const cameraUnits = useMemo(() => (cameraItems ?? []).filter(unit => isFieldUnit(unit) && unit.has_cameras).map(unit => ({ unit_id: unit.unit_id, name: pondName(unit) })), [cameraItems])
  // 选中的地块有相机才默认打开它、窗口写“当前地块”；否则从第一块有相机的地开始，窗口写“当前基地”
  const cameraUnit = fieldMode && cameraUnits.some(unit => unit.unit_id === pond?.selected) ? pond?.selected : undefined
  const moduleMessage = (module:string, empty:string) => unavailable || (config?.modules && !config.modules.includes(module) || status[module]==='DISABLED' ? '本基地未启用此栏目' : status[module]==='PARTIAL_UNAVAILABLE' ? '部分观测暂不可用；以下仅展示成功读取的数据。' : status[module]==='FORBIDDEN' ? '当前无权查看此栏目' : status[module]==='UNAVAILABLE' ? '数据暂不可用，请稍后重试' : empty)
  const mapPanel = <Panel eyebrow="基地网络" title={pond ? '基地公共地图与遥感' : '中国AI农业基地运营地图'} className="command-map-panel" extra={scope !== 'base' ? <label className="command-base-select">选择基地<select aria-label="选择基地" value={selectedId} onChange={event => onSelect?.(event.target.value)}>{!selectedId&&<option value="">请选择基地</option>}{stations.map(station => <option key={station.station_id} value={station.station_id}>{station.station_name}{station.screen_status==='INACTIVE'?' · 已停用':station.screen_status!=='ACTIVE'?' · 状态待核对':station.published_revision_id ? '' : station.station_id === selectedId && data?.demo ? ' · DEMO' : ' · 待发布'}</option>)}</select></label> : <small>全国底图 · 仅本站</small>}>
        <ScreenMap stations={stations} scope={scope} selectedStationId={selectedId} onSelect={onSelect} remoteStationIds={remoteStationIds} remotePendingStationIds={new Set(remoteCatalog.jobs.map(job=>job.station_id))} onOpenRemote={openRemote} remoteAreas={scope==='platform'?remoteCatalog.items.filter(item=>!item.station_id):[]} onOpenRemoteArea={openRemoteArea}/>
      </Panel>
  return <PermissionContext.Provider value={access}><main ref={root} className={`screens-main platform-command command-single-viewport ${preview?'screen-preview':''} command-scope-${scope} appearance-${display.appearance} command-theme-${config?.theme ?? 'forest'} command-font-${config?.font_size ?? 'normal'} command-layout-${config?.layout ?? 'standard'}`}>
    <header className={`command-brandbar${companyWebsite ? ' has-company-website' : ''}`}><div className="command-brand"><svg viewBox="0 0 48 48" aria-hidden="true"><circle cx="24" cy="24" r="21"/><path d="M12 29c8-1 14-6 19-14 2 9-2 17-12 21M18 31c5-7 10-11 17-14"/></svg><div><p>{config?.company_name || '华海农科'} <span>{scope==='platform'?'平台总屏':scope==='company'?'公司大屏':preview?'草稿预览 · 尚未发布':'独立基地大屏'}</span></p><h1>{title}</h1></div></div><div className="command-outbound-links">{marketEntry}{companyWebsite && <a className="command-company-website" href="https://flyspaceden.github.io/nm-ai/" target="_blank" rel="noopener noreferrer">进入公司网站<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a>}<a className="command-aimai-link" href="https://ai-maimai.com/explore?from=iot-screen" target="_blank" rel="noopener noreferrer" aria-label="爱买买（新标签打开）">爱买买<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M14 3h7v7m0-7L10 14"/><path d="M10 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-5"/></svg></a></div><div className="command-clock"><div className="command-clock-readout"><div className="command-clock-time"><span>北京时间</span><time>{clock(now)}</time></div><Suspense fallback={<span className="screen-lunar-loading">农历加载中…</span>}><ScreenLunarCalendar now={now}/></Suspense></div>{!preview&&<ScreenDisplayControls fullscreen={display.fullscreen} appearance={display.appearance} error={display.error} onFullscreen={()=>{void display.toggleFullscreen()}} onAppearance={display.toggleAppearance}/>}</div></header>
    {(navigation || scope !== 'platform') && <nav className="command-navigation" aria-label="大屏范围导航">{navigation}{scope !== 'platform' && <div className="command-context"><span>当前查看</span><strong>{selected?.station_name ?? '授权基地网络'}</strong></div>}{pond && <label className="command-pond-select">{unitKinds.fields ? unitKinds.ponds ? '塘口 / 地块' : '地块' : '塘口'}<select aria-label={'选择' + unitWord} value={pond.selected} disabled={!pond.catalog} onChange={event=>pond.select(event.target.value)}><option value="">{'请选择' + unitWord}</option>{unitKinds.fields ? <>{unitKinds.ponds && <optgroup label="塘口">{pond.catalog?.items.filter(unit=>!isFieldUnit(unit)).map(unit=><option key={unit.unit_id} value={unit.unit_id}>{pondName(unit)}</option>)}</optgroup>}<optgroup label="地块">{pond.catalog?.items.filter(isFieldUnit).map(unit=><option key={unit.unit_id} value={unit.unit_id}>{pondName(unit)}</option>)}</optgroup></> : pond.catalog?.items.map(unit=><option key={unit.unit_id} value={unit.unit_id}>{pondName(unit)}</option>)}</select></label>}{pond && <button type="button" disabled={pond.catalogBusy} onClick={pond.refresh}>重新读取</button>}</nav>}
    {(remoteStation || remoteArea) && <RemoteSensingDialog field={remoteField} appearance={display.appearance} theme={config?.theme ?? 'forest'} key={remoteStation?.station_id || remoteAreaId} summary={remoteArea || remote} job={remoteArea ? undefined : remoteJob} stationName={remoteStation?.station_name || remoteArea?.name || '区域遥感'} unavailable={remoteCatalog.status==='error'?'遥感服务暂不可用，请稍后重试。':undefined} onClose={()=>{setRemoteOpen(false);setRemoteAreaId('')}}/>}
    {pond?.message && <p className="command-pond-notice" role="status">{pond.message}</p>}
    {layoutOnly&&<p className="command-demo-notice" role="status">布局预览，发布后选择塘口或地块查看数据</p>}
    {pond ? fieldMode ? null : <div className="command-kpis" aria-label="当前塘口监测概览">{[['测点',pond.snapshot?.summary.point_count],['通道',pond.snapshot?.summary.channel_count],['网关',pond.snapshot?.summary.gateway_count],['探头',pond.snapshot?.summary.sensor_count],['活动预警',pond.snapshot?.summary.active_alert_count]].map(([label,value])=><article key={String(label)}><span>{label}</span><strong>{value==null?'—':String(value)}</strong></article>)}</div> : stats}
    {pond?.catalog?.test_only && <p className="command-demo-notice" role="status">{pond.catalog.synthetic_observations_allowed?'本地合成数据，不代表现场测量':'本地测试数据，不代表现场测量'}</p>}
    {data?.demo && <p className="command-demo-notice" role="status">DEMO 演示模式：当前基地暂无可展示的采集读数，指标及曲线为演示生成，不代表现场测量。{selected?.published_revision_id ? '告警与检测栏目保留实际记录。' : '独立基地屏尚未发布。'}</p>}
    {pond && fieldMode ? <ScreenFieldView key={'field:' + screenScope + ':' + pond.selected} field={pond.field} unitName={fieldUnit ? pondName(fieldUnit) : ''} stationName={selected?.station_name ?? ''} testOnly={Boolean(pond.catalog?.test_only)} message={pond.snapshotError} map={mapPanel} onOpenReport={documentId => openDetail('inspections', documentId)} onOpenTrend={config?.modules?.includes('trends') && fieldSlug ? focus => openDetail(focus.startsWith('nutrient:') ? 'nutrientTrend' : 'fieldTrend', focus) : undefined}
      alerts={<ScreenAlertOverview snapshot={pond.field ? {alerts: pond.field.alerts.items.map(row => ({...row})), module_status: {alerts: pond.field.alerts.module_status}} : undefined} water={null} readError="" unavailable={pond.snapshotError ? '本地块预警暂不可用' : ''} otherAlerts={fieldOtherAlerts} mainHasMore={pond.field?.alerts.has_more} words={FIELD_ALERT_WORDS} mainFirst onDetails={() => openDetail('alerts')}/>}/> :
    <div className="command-display-grid">
      {/* 方案 D：左半边整列是地图；右半边从上到下是 AI预警与处置 → 传感器最近读数 → AI 水质分析，超高时右栏内部滚动 */}
      {mapPanel}
      <div className="command-side-column">
        <ScreenAlertOverview snapshot={snapshot} water={water} readError={waterMonitor.error} unavailable={alertUnavailable} otherAlerts={otherAlerts} pondHealth={pond ? pond.snapshot?.alert_page?.health ?? null : undefined} mainHasMore={pond?.snapshot?.alert_page?.has_more} words={wholeBase ? BASE_ALERT_WORDS : undefined} onDetails={() => openDetail('alerts')}/>
        <ScreenSensorOverview title={layoutOnly?'指标与趋势':undefined} key={screenScope + ':' + (pond?.selected ?? '')} observations={!config || config.modules?.includes('metrics') !== false ? observations : []} metrics={data?.metrics ?? []} channels={data?.channels ?? []} message={pond ? pond.message || (status.metrics==='UNAVAILABLE'?'本塘传感器数据暂不可用':moduleMessage('metrics', '本塘暂无有效读数')) : unavailable || moduleMessage('metrics', '当前基地暂无观测')} onDetails={key => openDetail('telemetry', key)}/>
        {pond && <WaterAnalysisPanel key={'water:' + screenScope + ':' + pond.selected} value={waterAnalysis} onDetails={() => openDetail('water')}/>}
      </div>
    </div>}
    <nav className="command-module-dock" aria-label="大屏模块">
      <button type="button" onClick={() => openDetail('capabilities')}><span aria-hidden="true">◎</span>基地感知能力</button>
      {cameraSource && cameraUnits.length > 0 && <button type="button" onClick={() => openDetail('cameras')}><span aria-hidden="true">▣</span>摄像头</button>}
      <button type="button" onClick={() => openDetail('knowledge')}><span aria-hidden="true">▤</span>农事知识库</button>
      <button type="button" onClick={() => openDetail('alerts')}><span aria-hidden="true">△</span>病害预警</button>
      {!fieldMode && <button type="button" onClick={() => openDetail('advice')}><span aria-hidden="true">≋</span>增氧／投喂建议</button>}
      <button type="button" onClick={() => openDetail('inspections')}><span aria-hidden="true">◇</span>品质与安全检测</button>
    </nav>
    {pond && pondEnabled && !fieldMode && <ScreenDetailDialog key={'pond-alerts:' + screenScope} open={detail === 'alerts'} title={detailTitles.alerts} onClose={() => setDetailState(null)}>
      {pondEnabled && <><div hidden={Boolean(explanationId)}><PondAlertCenter key={pondCompany + ':' + pondStation} client={pondClient} company={pondCompany} fixedStation={pondStation} allowed compact onExplanation={pond?.selected ? id => setAlertExplanation({ context: explanationScope, id }) : undefined} readPage={readPondAlerts} scopeVersion={pond ? screenScope : JSON.stringify(access)} fixedUnit={pond?.selected} onSelectUnit={pond ? id=>{setDetailState(null);pond.select(id)} : undefined} screenData={pond ? {scope:screenScope,unit_id:pond.selected,current:pond.snapshot?.alert_page ?? null,other:pond.critical ? {items:pond.critical.items,has_more:pond.critical.has_more,excluded_unit_id:pond.critical.excluded_unit_id} : null,otherState:pond.critical ? ['OK','NO_DATA'].includes(pond.critical.module_status)?'READY':pond.critical.module_status==='DISABLED'?'DISABLED':'FORBIDDEN' : pond.criticalError?'UNAVAILABLE':'LOADING',message:pond.message || (status.alerts==='FORBIDDEN'?'无权查看该塘预警':status.alerts==='DISABLED'?'本塘预警栏目未启用':'本塘预警暂未读取')} : undefined} />{pond?.snapshot&&<ScreenPondLegacyAlerts key={pond.selected} rows={pond.snapshot.legacy_alerts} status={pond.snapshot.module_status.legacy_alerts}/>}</div>{explanationId && pond?.selected && <ScreenAlertExplanation key={explanationScope + ":" + explanationId} stationId={selectedId} unitId={pond.selected} alertId={explanationId} onBack={() => setAlertExplanation(null)} />}</>}
    </ScreenDetailDialog>}
    {detail === 'alerts' && pond && fieldMode && <ScreenDetailDialog key={detailKey + detail} title={detailTitles.alerts} contextLabel={'当前地块：' + (fieldUnit ? pondName(fieldUnit) : '')} onClose={() => setDetailState(null)}>
      <FieldAlertDetails field={pond.field} others={fieldOthers} message={pond.snapshotError} othersMessage={fieldOthersMessage}/>
    </ScreenDetailDialog>}
    {detail && !(pond && pondEnabled && detail === 'alerts') && !(fieldMode && detail === 'alerts') && <ScreenDetailDialog key={detailKey + detail} title={detailTitles[detail]} contextLabel={(detail === 'inspections' || detail === 'water' || detail === 'fieldTrend' || detail === 'nutrientTrend' || (detail === 'cameras' && cameraUnit)) && pond ? (fieldMode ? '当前地块：' + (fieldUnit ? pondName(fieldUnit) : '尚未选择') : (pond.selected ? '当前塘口：' : '当前' + unitWord + '：') + (pond.catalog?.items.find(item => item.unit_id === pond.selected)?.name || '尚未选择')) : undefined} onClose={() => setDetailState(null)} knowledge={detail === 'knowledge'}>
      {detail === 'capabilities' && <ScreenCapabilities compact key={selectedId} observations={sensing?.observations ?? []} metrics={data?.metrics} status={sensing?.module_status?.metrics} weatherStatus={pond?.selectedField ? sensing?.module_status?.weather : undefined} unavailableReason={sensing ? undefined : unavailable || undefined} loading={capabilityPending} refreshError={capabilityError} remote={remote} remoteJob={remoteJob} remoteField={fieldView} remoteStatus={remoteCatalog.status} onOpenRemote={openRemote}/>}
      {detail === 'knowledge' && <><div className="command-detail-tabs" role="group" aria-label="知识库分类"><button aria-pressed={knowledgeTab === 'pathogens'} onClick={() => setKnowledgeTab('pathogens')}>病虫害</button><button aria-pressed={knowledgeTab === 'feed'} onClick={() => setKnowledgeTab('feed')}>水产饲料营养</button></div>{knowledgeTab === 'pathogens' ? <KnowledgeWorkspace stationId={selected?.station_id} stationType={selected?.station_type} stationName={selected?.station_name ?? '未选择基地'} assessment={water?.knowledge_assessment} error={waterMonitor.error} deviceSource={knowledgeDevice} onRefresh={waterMonitor.refresh}/> : <FeedKnowledgeWorkspace stationName={selected?.station_name ?? '未选择基地'}/>}</>}
      {detail === 'advice' && <><div className="command-detail-tabs" role="group" aria-label="建议分类"><button aria-pressed={adviceTab === 'aeration'} onClick={() => setAdviceTab('aeration')}>增氧建议</button><button aria-pressed={adviceTab === 'feeding'} onClick={() => setAdviceTab('feeding')}>投喂建议</button></div>{adviceTab === 'aeration' ? !preview && selected && !pond?.snapshotError && validAerationAdvice(pond ? currentPondAdvice?.value : water?.aeration_advice, selected.station_id) ? <AerationAdviceCard value={pond ? currentPondAdvice?.value : water?.aeration_advice} stationId={selected.station_id} now={now} readError={Boolean(pond ? currentPondAdvice?.error : waterMonitor.error)}/> : <p className="command-empty">{(pond ? currentPondAdvice?.error : waterMonitor.error) ? '增氧数据读取失败，请稍后重试。' : pond ? !currentPondAdvice ? '正在读取增氧建议…' : '本塘暂无匹配的增氧方案。' : '当前基地暂无有效增氧预测。'}</p> : <div className="command-feeding"><h3>投喂建议</h3><p>当前暂无本塘的投喂推荐量。</p>{pond && <ScreenPondAdvice rows={pond.snapshot?.advice??[]} status={pond.snapshot?.module_status.advice}/>}</div>}</>}
      {detail === 'alerts' && pond && <p className="command-empty">{moduleMessage('alerts', '无权查看该塘预警')}</p>}
      {detail === 'alerts' && !pond && <ScreenAlertDetails key={selectedId} stationId={selectedId} snapshot={water} error={waterMonitor.error} refresh={waterMonitor.refresh} monitoringEnabled={knowledgeDevice} alerts={status.alerts === 'FORBIDDEN' ? [] : snapshot?.alerts ?? []} alertsAvailable={Boolean(snapshot) && !unavailable && (!config?.modules || config.modules.includes('alerts')) && !['UNAVAILABLE', 'PARTIAL_UNAVAILABLE', 'DISABLED', 'FORBIDDEN'].includes(status.alerts ?? '')} alertMessage={moduleMessage('alerts', snapshot ? '当前无待处置告警' : '预警数据尚未读取，暂不能判断当前状态')} analysis={preview ? <p className="command-empty">配置预览不读取病害分析数据，请返回正式大屏查看。</p> : <CommandDiseasePreview waterMonitor={{...waterMonitor, snapshot: water}} key={selectedId} stationId={selected?.station_id} enabled={!preview&&(scope==='base'||selected?.screen_status==='ACTIVE')} deviceSource={selected?.source_type === 'DEVICE'}/>}/>}
      {detail === 'telemetry' && <><PlatformTelemetry key={detailKey} focusKey={detailState?.focus} historyChannels={pond?.snapshot?.history_channels} screenPond={pond?.catalog && pond.selected ? {frame:pond.catalog,unit_id:pond.selected,onScopeChanged:pond.invalidate} : undefined} slug={data?.slug} revision={data?.boot.revision.revision_id} observations={observations} metrics={data?.metrics ?? []} channels={data?.channels ?? []} trendEnabled={Boolean(config?.modules?.includes('trends'))} hours={config?.trend_hours ?? 6} showMetrics={!config || config.modules?.includes('metrics') !== false} demoStationId={data?.demo ? selected?.station_id : undefined} notice={status.metrics === 'PARTIAL_UNAVAILABLE' ? moduleMessage('metrics', '') : undefined} message={unavailable || moduleMessage('metrics', '当前基地暂无观测')}/>{pond&&<ScreenPondLegacyReadings key={pond.selected} rows={pond.snapshot?.legacy_observations??[]} status={pond.snapshot?.module_status.legacy_metrics} metrics={pond.snapshot?.metrics}/>}</>}
      {detail === 'fieldTrend' && pond && fieldMode && pond.catalog && pond.selected && fieldSlug && <FieldTrendPanel field={pond.field} focus={detailState?.focus} onFocus={focus => openDetail('fieldTrend', focus)} frame={pond.catalog} unitId={pond.selected} onScopeChanged={pond.invalidate} slug={fieldSlug} revision={pond.catalog.revision_id} hours={config?.trend_hours ?? 6} metrics={data?.metrics ?? []}/>}
      {detail === 'nutrientTrend' && pond && fieldMode && <NutrientTrendPanel field={pond.field} message={pond.snapshotError} focus={detailState?.focus} onFocus={focus => openDetail('nutrientTrend', focus)}/>}
      {detail === 'inspections' && (pond ? <>{pond.catalog && pond.selected ? fieldMode ? <ScreenPondDocuments key={pond.catalog.scope_fingerprint + ':' + pond.selected} frame={pond.catalog} unitId={pond.selected} onScopeChanged={pond.invalidate} place="本地块" focusDocumentId={detailState?.focus}/> : <ScreenPondDocuments key={pond.catalog.scope_fingerprint + ':' + pond.selected} frame={pond.catalog} unitId={pond.selected} onScopeChanged={pond.invalidate}/> : <p className="command-empty">{pond.message || '请选择' + unitWord + '查看资质与检测资料'}</p>}{pond.selected && (Boolean(pond.snapshot?.inspections.length) || Boolean(pond.snapshot && !['DISABLED','NO_DATA','OK'].includes(pond.snapshot.module_status.inspections))) && <ScreenPondInspections rows={pond.snapshot?.inspections??[]} status={pond.snapshot?.module_status.inspections}/>}</> : <><div className="command-record-list">{snapshot?.inspections?.length ? snapshot.inspections.map((row, index) => <article key={text(row.inspection_id, String(index))}><strong>检测批次 {text(row.batch_id)}</strong><p>{({PASS:'检测通过',FAIL:'检测未通过',INCONCLUSIVE:'结论待定'} as Record<string,string>)[text(row.status)] ?? text(row.status)}</p></article>) : <p className="command-empty">{moduleMessage('inspections', '暂无已完成检测记录')}</p>}</div><div className="command-tags">{['病毒病菌', '动物 DNA', '植物 DNA', '无抗', '药残'].map(label => <span key={label}>{label}</span>)}</div><small>检测方向展示，不代表已取得对应检测结果</small></>)}
      {detail === 'cameras' && cameraSource && <ScreenCameraPanel source={cameraSource} units={cameraUnits} initialUnitId={cameraUnit}/>}
      {detail === 'water' && (validWaterAnalysis(waterAnalysis) ? <WaterAnalysisDetail value={waterAnalysis}/> : <p className="command-empty">暂无分析：数据恢复后自动更新。</p>)}
    </ScreenDetailDialog>}

    <footer className="command-footer">{footer ?? <><span>{config?.footer}</span><span>仅展示当前基地获授权数据</span></>}</footer>
  </main></PermissionContext.Provider>
}

export default function CommandScreen(props: Parameters<typeof CommandScreenContent>[0]) {
  const [client] = useState(() => new FarmClient()), runId = localAlertDrillRun()
  if (!runId) return pondScreenEnabled(props.account) && !props.preview ? <PondCommandScreen {...props} /> : <CommandScreenContent {...props} />
  const company = props.stations.find(station => station.station_id === props.selectedId)?.organization_id ?? ''
  return <AlertDrillView key={company + ':' + runId} client={client} company={company} runId={runId.toLowerCase()} />
}

function PondCommandScreen(props: Parameters<typeof CommandScreenContent>[0]) {
 const selected=props.stations.find(station=>station.station_id===props.selectedId),access=useContext(PermissionContext)
 const screenEnabled=props.scope==='base'||selected?.screen_status==='ACTIVE'
 const pond=useScreenPond({station:props.selectedId,organization:selected?.organization_id,account:props.account,permissionVersion:JSON.stringify(access),enabled:screenEnabled&&Boolean(props.selectedId)&&(props.scope==='base'||Boolean(selected?.published_revision_id))})
 const catalog=pond.catalog,station=catalog?.station
 const mapped=catalog&&selected ? {...selected,organization_id:catalog.organization_id,station_name:String(station?.station_name),province:typeof station?.province==='string'?station.province:null,city:typeof station?.city==='string'?station.city:null,latitude:typeof station?.latitude==='number'?station.latitude:null,longitude:typeof station?.longitude==='number'?station.longitude:null,source_type:typeof station?.source_type==='string'?station.source_type:undefined,data_truth:typeof station?.data_truth==='string'?station.data_truth:undefined} : selected
 const stations=props.stations.map(item=>mapped&&item.station_id===mapped.station_id?mapped:item)
 const snapshot=pond.snapshot
 const data:CommandData|null=catalog&&snapshot?{slug:String(catalog.screen.slug??catalog.station_id),boot:{revision:{revision_id:catalog.revision_id,config:catalog.config}},snapshot:{...snapshot,alerts:snapshot.alerts.map(item=>({...item})),inspections:snapshot.inspections.map(item=>({...item})),advice:snapshot.advice.map(item=>({...item}))},metrics:snapshot.metrics,channels:snapshot.channels}:null
 return <CommandScreenContent {...props} stations={stations} title={props.scope==='base' ? catalog?.config.title || mapped?.station_name || props.title : props.title} config={catalog?.config} data={data} unavailable={screenEnabled?pond.message:props.unavailable} capabilitySnapshot={data?.snapshot ?? null} capabilityPending={!snapshot&&Boolean(pond.selected)&&!pond.snapshotError&&!pond.field} capabilityError={false} pond={screenEnabled?pond:undefined}/>
}
