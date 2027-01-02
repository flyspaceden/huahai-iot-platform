import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import PondWorkspace from './PondWorkspace'
import type { Pond } from './ponds'
import { validPondDetail } from './ponds'
import { adminApi } from './api'
import { useMapViewport } from './MapViewport'
import './remote-sensing.css'
import RemoteWaterQuality, {type CandidateWaterQuality, type WaterQualityPolicy} from './RemoteWaterQuality'

export type RemoteSummary = {
  job_id?: string | null; config_revision?: number | null;
  dataset_id: string; version: string; name: string; station_id: string | null;
  association: 'TEMPORARY' | 'BASE_CLIPPED'; ownership_status: 'UNCONFIRMED' | 'CONFIRMED';
  observed_at: string; source: string; analysis_pixel_m: number; valid_area_pct: number;
  candidate_count: number; water_area_m2: number; water_area_mu: number;
  bbox_wgs84: number[]; image_size: [number, number]; conclusions: string[]; credit: string;
  automatic_refresh?: boolean; last_checked_at?: string | null; next_check_at?: string | null;
  update_status?: string | null; update_message?: string | null;
}
export type RemoteJob = {job_id:string;station_id:string;config_revision:number;ownership_status:'CONFIRMED'|'UNCONFIRMED';status:'QUEUED'|'WAITING_OWNERSHIP'|'UPDATED'|'NO_NEW_IMAGE'|'NO_USABLE_IMAGE'|'FAILED';message:string;last_checked_at:string|null;next_check_at:string|null}
type WaterFeature = { water_quality?:CandidateWaterQuality; id: string; label: string; path: string; area_m2: number; area_mu: number; longitude: number; latitude: number; mndwi: number; status: 'WATER_OBSERVED'; verification: 'UNVERIFIED' }
export type RemoteDetail = RemoteSummary & { pond_catalog_version?:string;ponds?:Pond[];image_bbox_wgs84?:number[];boundary_version?:number;can_edit_boundaries?:boolean; water_quality?:WaterQualityPolicy|null; image_url: string; features: WaterFeature[]; method: Record<string, string> }
export const remoteDate = (value: string) => value.slice(0, 10)
export const remoteNumber = (value: number) => new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 1 }).format(value)
const remoteTime = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat('zh-CN', {timeZone:'Asia/Shanghai',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hour12:false}).format(new Date(value)) : '待检查'

export function RemoteJobStatus({job, field = false}:{job:RemoteJob; field?: boolean}) {
  return <div className="rs-refresh-status rs-job-status" role="status"><strong>{job.status==='WAITING_OWNERSHIP'?'范围归属待确认':job.status==='QUEUED'?'遥感任务已排队':job.status==='FAILED'?'遥感检查暂未成功':'等待合格遥感影像'}</strong><p>{job.message}</p>{job.last_checked_at&&<small>上次检查 {remoteTime(job.last_checked_at)} · 下次 {remoteTime(job.next_check_at)}（北京）</small>}<small>后台自动获取 · 每五天检查{field ? '' : ' · 候选待核验'}</small></div>
}

export function RemoteRefreshStatus({ summary }: { summary: RemoteSummary }) {
  if (!summary.automatic_refresh) return null
  return <div className="rs-refresh-status" data-status={summary.update_status}><strong>服务器自动检查 · 每5天</strong><small>上次 {remoteTime(summary.last_checked_at)} · 下次 {remoteTime(summary.next_check_at)}（北京）</small><p>{summary.update_message}</p></div>
}

export function useRemoteCatalog(enabled: boolean, scopeKey: string, path = '/remote-sensing') {
  const key = JSON.stringify([scopeKey, path])
  const [state, setState] = useState<{ key: string; items: RemoteSummary[]; jobs: RemoteJob[]; status: 'loading' | 'ready' | 'error' }>({ key: '', items: [], jobs: [], status: 'loading' })
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    let active = true
    let generation = 0
    let inFlight: number | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    setState({ key, items: [], jobs: [], status: enabled ? 'loading' : 'ready' })
    const load = () => {
      if (!active || !enabled || inFlight !== undefined || document.visibilityState === 'hidden') return
      const requestGeneration = ++generation
      inFlight = requestGeneration
      void (async () => { return await adminApi.read<{ items: RemoteSummary[]; jobs?: RemoteJob[] }>(path) })().then(result => {
        if (!Array.isArray(result.items) || result.items.some(item => !item.dataset_id || !Number.isFinite(item.water_area_mu) || !Number.isFinite(Date.parse(item.observed_at)) || item.bbox_wgs84.length !== 4 || item.bbox_wgs84.some(value => !Number.isFinite(value)))) throw new Error('REMOTE_RESPONSE_INVALID')
        if (result.items.some(item => item.automatic_refresh && (!Number.isFinite(Date.parse(item.last_checked_at ?? '')) || !Number.isFinite(Date.parse(item.next_check_at ?? '')) || typeof item.update_message !== 'string'))) throw new Error('REMOTE_RESPONSE_INVALID')
        if (result.jobs!==undefined && (!Array.isArray(result.jobs) || result.jobs.some(job=>!job.station_id || !/^base-[0-9a-f]{32}$/.test(job.job_id) || !Number.isInteger(job.config_revision) || job.config_revision<1 || !['CONFIRMED','UNCONFIRMED'].includes(job.ownership_status) || typeof job.message!=='string' || !['QUEUED','WAITING_OWNERSHIP','UPDATED','NO_NEW_IMAGE','NO_USABLE_IMAGE','FAILED'].includes(job.status) || [job.last_checked_at,job.next_check_at].some(value=>value!==null&&!Number.isFinite(Date.parse(value)))))) throw new Error('REMOTE_RESPONSE_INVALID')
        if (active && generation === requestGeneration) setState({ key, items: result.items, jobs: result.jobs??[], status: 'ready' })
      }).catch(reason => { if (active && generation === requestGeneration) {
        const temporary = reason instanceof Error && /^(ADMIN_HTTP_50[234]|ADMIN_NETWORK_UNAVAILABLE)(?:\s|$)/.test(reason.message)
        setState(previous => ({ key, items: temporary && previous.key === key ? previous.items : [], jobs:temporary && previous.key===key?previous.jobs:[], status: 'error' }))
      } }).finally(() => {
        if (inFlight === requestGeneration) inFlight = undefined
        if (active && generation === requestGeneration) timer = setTimeout(load, 30000)
      })
    }
    const recheck = () => { if (timer) clearTimeout(timer); load() }
    const invalidate = () => { generation++; inFlight = undefined; setState({ key, items: [], jobs: [], status: enabled ? 'loading' : 'ready' }); recheck() }
    const channel = enabled && typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('huahai-session-state') : null
    if (channel) channel.onmessage = event => { if (event.data?.type === 'auth-changed' || event.data === 'logout') invalidate() }
    document.addEventListener('visibilitychange', recheck)
    window.addEventListener('focus', recheck)
    load()
    return () => { active = false; generation++; if (timer) clearTimeout(timer); channel?.close(); document.removeEventListener('visibilitychange', recheck); window.removeEventListener('focus', recheck) }
  }, [enabled, key, path, retry])
  return { items: enabled && state.key === key ? state.items : [], jobs:enabled&&state.key===key?state.jobs:[], status: !enabled ? 'ready' : state.key === key ? state.status : 'loading', retry: () => setRetry(value => value + 1) }
}

export default function RemoteSensingDialog({ summary, stationName, unavailable, onClose, job, appearance, theme, field = false }: { summary?: RemoteSummary; stationName: string; unavailable?: string; onClose: () => void; job?:RemoteJob; appearance?: 'light' | 'dark'
  /** 大屏配置的配色方案（forest/ocean/slate）：弹层挂在 body 上，需要自己带上，暗色底面才与大屏同一色相。 */
  theme?: string
  /** 看的是种植地块（不是鱼塘） */
  field?: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null)
  const [result, setResult] = useState<RemoteDetail | null>(null)
  const [error, setError] = useState('')
  const [selectedId, setSelectedId] = useState('')
  const [imageError, setImageError] = useState(false)
  const [retry, setRetry] = useState(0)
  const currentResult = result?.dataset_id === summary?.dataset_id && result?.version === summary?.version && result?.station_id === summary?.station_id ? result : null
  useEffect(() => {
    const element = dialog.current, opener = document.activeElement
    if (element?.showModal) element.showModal(); else element?.setAttribute('open', '')
    return () => { element?.close?.(); if (opener instanceof HTMLElement && opener.isConnected) opener.focus() }
  }, [])
  useEffect(() => {
    let active = true
    setResult(null); setError(''); setSelectedId(''); setImageError(false)
    if (summary) void adminApi.read<RemoteDetail>('/remote-sensing/' + encodeURIComponent(summary.dataset_id)).then(value => {
      if (value.dataset_id !== summary.dataset_id || value.version !== summary.version || value.station_id !== summary.station_id || !Array.isArray(value.features) || value.features.length !== value.candidate_count || value.image_url !== '/api/iot/admin/v1/remote-sensing/' + encodeURIComponent(summary.dataset_id) + '/image') throw new Error('REMOTE_RESPONSE_INVALID')
      if (!validPondDetail(value)) throw new Error('REMOTE_POND_RESPONSE_INVALID')
      if (active) setResult(value)
    }).catch(() => { if (active) setError('遥感数据暂不可用，或当前账号已无查看权限。') })
    return () => { active = false }
  }, [summary?.dataset_id, summary?.version, retry])
  return createPortal(<dialog ref={dialog} className={'rs-dialog' + (appearance ? ' sc-portal appearance-' + appearance + (theme ? ' command-theme-' + theme : '') : '')} aria-labelledby="rs-title" onCancel={event => { event.preventDefault(); onClose() }} onClick={event => { if (event.target === event.currentTarget) onClose() }}>
    <header className="rs-header"><div><span className="rs-kicker">真实遥感观测</span><h2 id="rs-title">{stationName} <span>{field ? '地块识别' : '塘面识别'}</span></h2><p>{summary?.name ?? '基地遥感'}{summary && <> · 影像日期 <strong>{remoteDate(summary.observed_at)}</strong></>}</p></div><div className="rs-header-actions">{!(field && summary) && <span className="rs-status">{result?.pond_catalog_version?'档案与逐期观测':summary?'候选待核验':job?.status==='WAITING_OWNERSHIP'?'归属待确认':'等待影像'}</span>}<button type="button" onClick={onClose} aria-label="关闭遥感弹窗">×</button></div></header>
    {error ? <div className="rs-empty" role="alert"><h3>暂时无法读取遥感</h3><p>{error}</p><button onClick={() => setRetry(value => value + 1)}>重新读取</button></div> : !summary && job ? <div className="rs-empty"><RemoteJobStatus job={job} field={field}/><p>只有通过质量检查的真实影像才会显示{field ? '' : '塘面分布和面积'}，影像日期以实际拍摄时间为准。</p></div> : !summary ? <div className="rs-empty" role="status"><h3>暂无可查看的遥感数据</h3>{unavailable && <p>{unavailable}</p>}</div> : !currentResult ? <div className="rs-empty" role="status">{field ? '正在读取真实遥感影像…' : '正在读取真实遥感影像与候选水面…'}</div> : field ? <FieldRemoteContent key={currentResult.dataset_id} result={{...currentResult,...summary}} imageError={imageError} onImageError={() => setImageError(true)} /> : <RemoteContent key={currentResult.dataset_id} result={{...currentResult,...summary}} selectedId={selectedId} onSelect={setSelectedId} imageError={imageError} onImageError={() => setImageError(true)} />}
  </dialog>, document.body)
}

/** 种植地块：只看卫星图和影像日期，不放鱼塘的水面识别结果。 */
function FieldRemoteContent({ result, imageError, onImageError }: { result: RemoteDetail; imageError: boolean; onImageError: () => void }) {
  const [width, height] = result.image_size
  const viewport = useMapViewport(width, height, {allowFullViewPan:true})
  return <div className="rs-layout rs-layout-field"><section className="rs-map-section" aria-label="卫星影像"><div className="rs-map-toolbar"><span>{result.source}</span><div><button onClick={() => viewport.zoomBy(.7)} disabled={viewport.zoom === 1} aria-label="缩小遥感地图">−</button><button onClick={() => viewport.zoomBy(1.4)} aria-label="放大遥感地图">＋</button><button onClick={viewport.reset}>全貌</button></div></div>
    <div className="rs-map-stage">{imageError ? <p role="alert">影像暂不可用。</p> : <svg ref={viewport.svg} viewBox={viewport.viewBox} {...viewport.pointerEvents} onDragStart={event=>event.preventDefault()} role="img" aria-label={`${result.name}真实卫星影像，支持拖动缩放`}><image href={result.image_url} width={width} height={height} onError={onImageError} /></svg>}</div>
    <p className="rs-image-caption">影像拍摄于 {remoteDate(result.observed_at)}，呈现影像当日状态。{result.credit}</p><RemoteRefreshStatus summary={result}/></section></div>
}

function LegacyRemoteContent({ result, selectedId, onSelect, imageError, onImageError }: { result: RemoteDetail; selectedId: string; onSelect: (id: string) => void; imageError: boolean; onImageError: () => void }) {
  const [width, height] = result.image_size
  const viewport = useMapViewport(width, height, {allowFullViewPan:true})
  const selected = result.features.find(feature => feature.id === selectedId)
  const select = (id: string) => {
    onSelect(id)
    const index = result.features.findIndex(feature=>feature.id===id)
    const outline = viewport.svg.current?.querySelectorAll<SVGPathElement>('.rs-water')[index]
    const bounds = outline?.getBBox?.()
    if (bounds) {
      const padding = Math.max(12, Math.max(bounds.width,bounds.height)/2)
      viewport.focus([{x:bounds.x-padding,y:bounds.y-padding},{x:bounds.x+bounds.width+padding,y:bounds.y+bounds.height+padding}])
    }
    viewport.svg.current?.scrollIntoView?.({block:'center'})
  }
  const choose = (feature: WaterFeature) => { if (!viewport.gestured.current) select(feature.id) }
  return <div className="rs-layout"><section className="rs-map-section" aria-label="卫星影像与候选水面"><div className="rs-map-toolbar"><span>{result.source} <small>{result.analysis_pixel_m} 米分析网格</small></span><div><button onClick={() => viewport.zoomBy(.7)} disabled={viewport.zoom === 1} aria-label="缩小遥感地图">−</button><button onClick={() => viewport.zoomBy(1.4)} aria-label="放大遥感地图">＋</button><button onClick={viewport.reset}>全貌</button>{selected&&<button onClick={()=>select(selected.id)}>定位选中</button>}</div></div><div className="rs-map-stage">{imageError ? <p role="alert">影像暂不可用，候选轮廓暂不绘制。</p> : <svg ref={viewport.svg} viewBox={viewport.viewBox} {...viewport.pointerEvents} onDragStart={event=>event.preventDefault()} role="img" aria-label={`${result.name}真实卫星影像及候选塘面，支持拖动缩放`}><image href={result.image_url} width={width} height={height} onError={onImageError} />{result.features.map(feature => <g key={feature.id} role="button" tabIndex={feature.id === (selected?.id || result.features[0]?.id) ? 0 : -1} aria-label={`查看候选 ${feature.label}，水面 ${feature.area_mu} 亩`} onClick={() => choose(feature)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); select(feature.id) } }}><path d={feature.path} className={'rs-water' + (selectedId === feature.id ? ' is-selected' : '')} vectorEffect="non-scaling-stroke" fillRule="evenodd" /><title>{feature.label} · {feature.area_mu} 亩 · 候选待核验</title></g>)}</svg>}</div><div className="rs-map-legend"><span><i />候选待核验</span><span><i />当前选中</span><small>拖动移动 · 滚轮或双指缩放</small></div><p className="rs-image-caption">影像拍摄于 {remoteDate(result.observed_at)}，呈现影像当日状态。{result.credit}</p></section>
    <aside className="rs-details"><RemoteIntro result={result}/><section className="rs-water-detail" aria-live="polite"><h3>{selected ? `候选 ${selected.label}` : '点击塘面查看详情'}</h3><select className="rs-water-select" aria-label="选择候选塘面" value={selectedId} onChange={event=>select(event.target.value)}><option value="">选择候选塘面</option>{result.features.map(feature=><option key={feature.id} value={feature.id}>{feature.label} · {feature.area_mu} 亩</option>)}</select>{selected ? <><dl><div><dt>可见水面面积</dt><dd>{remoteNumber(selected.area_mu)} 亩 <small>／ {remoteNumber(selected.area_m2)} m²</small></dd></div><div><dt>塘面状态</dt><dd>有水 <small>／ 影像当日判定</small></dd></div><div><dt>核验状态</dt><dd className="rs-pending">候选待核验</dd></div><div><dt>真实塘号</dt><dd>暂未关联</dd></div><div><dt>晒塘判定</dt><dd>未评估</dd></div></dl><p>晒塘需已核实塘口边界和多期影像，当前未评估。</p><small>轮廓为可见水面，尚未确认养殖用途或权属边界。</small></> : <p>在影像上选择橙色轮廓，可查看该候选的面积与状态。</p>}</section>
      <RemoteWaterQuality policy={result.water_quality} feature={selected} candidateCount={result.candidate_count}/>
      <details className="rs-method"><summary>识别方法与依据</summary>{Object.entries(result.method).map(([key, value]) => <p key={key}>{value}</p>)}{selected && <p>该候选 MNDWI 中位数：{selected.mndwi}</p>}</details>
    </aside></div>
}

function RemoteIntro({result}:{result:RemoteDetail}) { return <><div className="rs-facts"><div><span>候选塘状水面</span><strong>{result.candidate_count}<small>处</small></strong></div><div><span>可见水面合计</span><strong>{remoteNumber(result.water_area_mu)}<small>亩</small></strong></div><div><span>有效观测覆盖</span><strong>{remoteNumber(result.valid_area_pct)}<small>%</small></strong></div></div>
      <RemoteRefreshStatus summary={result}/><section className="rs-conclusions"><h3>影像分析结论</h3>{result.conclusions.map(line => <p key={line}>{line}</p>)}{result.association === 'TEMPORARY' && <div className="rs-association">临时关联 · 归属未确认<br /><small>区域样区仅平台管理员可见</small></div>}</section></> }

function RemoteContent(props:Parameters<typeof LegacyRemoteContent>[0]) {
  return props.result.pond_catalog_version==='pond-catalog-v1' && props.result.ponds && props.result.image_bbox_wgs84
    ? <PondWorkspace result={props.result} intro={<RemoteIntro result={props.result}/>} />
    : <LegacyRemoteContent {...props}/>
}
