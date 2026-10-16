import { useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { adminApi } from './api'
import { useMapViewport } from './MapViewport'
import type { RemoteDetail } from './RemoteSensing'
import RemoteWaterQuality from './RemoteWaterQuality'
import PondHistory from './PondHistory'
import PondStandards from './PondStandards'
import { boundaryPath, type Boundary, type Pond } from './ponds'

type Entry = {pond_id:string;label:string;boundary:Boundary;source:string;created_at:string}

export default function PondWorkspace({result,intro}:{result:RemoteDetail;intro:ReactNode}) {
  const [ponds,setPonds]=useState(result.ponds!),[version,setVersion]=useState(result.boundary_version!),[selectedId,setSelectedId]=useState('')
  const [drawing,setDrawing]=useState(false),[points,setPoints]=useState<number[][]>([]),[editing,setEditing]=useState<Boundary|null>(null)
  const [label,setLabel]=useState(''),[saving,setSaving]=useState(false),[error,setError]=useState(''),[imageError,setImageError]=useState(false)
  const [cursor,setCursor]=useState({x:result.image_size[0]/2,y:result.image_size[1]/2})
  const pending=useRef<{json:string;key:string}|null>(null),alive=useRef(true)
  useEffect(()=>{alive.current=true;return()=>{alive.current=false}},[])
  const [width,height]=result.image_size,bbox=result.image_bbox_wgs84!
  const viewport=useMapViewport(width,height,{allowFullViewPan:true})
  useEffect(()=>{
    if(!drawing)return
    const [x,y,w,h]=viewport.viewBox.split(' ').map(Number)
    setCursor(old=>({x:Math.max(Math.max(0,x),Math.min(Math.min(width,x+w),old.x)),y:Math.max(Math.max(0,y),Math.min(Math.min(height,y+h),old.y))}))
  },[drawing,viewport.viewBox,width,height])
  const visible=useMemo(()=>{
    const active=ponds.filter(p=>!p.superseded_by),counts=new Map<string,number>()
    for(const p of active)counts.set(p.label,(counts.get(p.label)??0)+1)
    return active.map(p=>({...p,display_label:counts.get(p.label)!>1?`${p.label} · 档案${p.pond_id.slice(-8)}`:p.label,display_path:boundaryPath(p.boundary,bbox,result.image_size)}))
  },[ponds,bbox,result.image_size]),selected=visible.find(p=>p.pond_id===selectedId)
  const toPixel=(p:number[])=>[(p[0]-bbox[0])/(bbox[2]-bbox[0])*width,(bbox[3]-p[1])/(bbox[3]-bbox[1])*height]
  const toGeo=(x:number,y:number)=>[bbox[0]+x/width*(bbox[2]-bbox[0]),bbox[3]-y/height*(bbox[3]-bbox[1])]
  function select(id:string){
    if(drawing||editing)return
    setSelectedId(id);setError('');setLabel('')
    const pond=visible.find(p=>p.pond_id===id)
    if(pond){const pixels=pond.boundary.coordinates.flat().map(toPixel),xs=pixels.map(p=>p[0]),ys=pixels.map(p=>p[1]);const pad=Math.max(12,(Math.max(...xs)-Math.min(...xs))/2,(Math.max(...ys)-Math.min(...ys))/2);viewport.focus([{x:Math.min(...xs)-pad,y:Math.min(...ys)-pad},{x:Math.max(...xs)+pad,y:Math.max(...ys)+pad}])}
  }
  function addPoint(x:number,y:number){
    if(points.length>=128){setError('最多128个边界点，请完成或撤销末点。');return}
    const point=toGeo(x,y)
    if(point[0]<result.bbox_wgs84[0]||point[0]>result.bbox_wgs84[2]||point[1]<result.bbox_wgs84[1]||point[1]>result.bbox_wgs84[3]){setError('边界点需在已保存的监测范围内。');return}
    setPoints(p=>[...p,point]);setError('')
  }
  function drawClick(event:MouseEvent<SVGSVGElement>){
    if(!drawing||viewport.gestured.current)return
    const svg=event.currentTarget,ctm=svg.getScreenCTM?.()
    if(ctm&&svg.createSVGPoint){const p=svg.createSVGPoint();p.x=event.clientX;p.y=event.clientY;const local=p.matrixTransform(ctm.inverse());addPoint(local.x,local.y)}
    else{const rect=svg.getBoundingClientRect(),[x,y,w,h]=viewport.viewBox.split(' ').map(Number);addPoint(x+(event.clientX-rect.left)/rect.width*w,y+(event.clientY-rect.top)/rect.height*h)}
  }
  function finish(){if(points.length>=3){setEditing({type:'Polygon',coordinates:[[...points,points[0]]]});setDrawing(false);setLabel('新增塘口')}}
  function beginDrawing(){const [x,y,w,h]=viewport.viewBox.split(' ').map(Number);setCursor({x:Math.max(0,Math.min(width,x+w/2)),y:Math.max(0,Math.min(height,y+h/2))});setDrawing(true);setPoints([]);setSelectedId('');setError('');viewport.svg.current?.focus()}
  function cancel(){if(saving)return;setDrawing(false);setEditing(null);setPoints([]);setError('');setLabel('')}
  async function save(confirm?:Pond){
    const body={expected_version:version,label:label.trim()||confirm?.label||'',...(confirm?{source_pond_id:confirm.pond_id}:{boundary:editing})},json=JSON.stringify(body)
    if(!body.label){setError('请填写塘口名称。');return}
    if(pending.current?.json!==json)pending.current={json,key:crypto.randomUUID()}
    setSaving(true);setError('')
    try{
      const next=await adminApi.mutate<{entry:Entry;boundary_version:number}>(`/remote-sensing/${encodeURIComponent(result.dataset_id)}/pond-boundaries`,'POST',body,{idempotencyKey:pending.current.key})
      if(!next.entry?.pond_id||!Number.isInteger(next.boundary_version))throw new Error('塘界保存结果无效')
      if(alive.current){const record=next.entry;setPonds(old=>{const existing=old.find(p=>p.pond_id===record.pond_id);const pond:Pond={...(existing??{}),pond_id:record.pond_id,label:record.label,boundary:record.boundary,source:record.source,verification:'CONFIRMED',first_seen_at:existing?.first_seen_at??record.created_at,last_observed_at:existing?.last_observed_at??null,observation:existing?.observation??{status:'NOT_EFFECTIVELY_OBSERVED',observed_at:result.observed_at,water_area_m2:null,water_quality:null,reason:'AWAITING_OBSERVATION'}};return [...old.filter(p=>p.pond_id!==record.pond_id),pond]});setVersion(next.boundary_version);setSelectedId(record.pond_id);setEditing(null);setPoints([]);setDrawing(false);setLabel('');pending.current=null}
    }catch{if(alive.current)setError('保存未确认，请重试；越界、交叉边界或版本冲突时请重新绘制或打开弹窗。')}
    finally{if(alive.current)setSaving(false)}
  }
  const observed=selected?.observation.status==='WATER_OBSERVED'
  return <div className="rs-layout" onKeyDown={e=>{if(e.key==='Escape'&&(drawing||editing)){e.preventDefault();e.stopPropagation();cancel()}}}>
    <section className="rs-map-section" aria-label="卫星影像与塘口档案"><div className="rs-map-toolbar"><span>{result.source}<small>塘口档案 · 原生10米辅助</small></span><div><button onClick={()=>viewport.zoomBy(.7)} disabled={viewport.zoom===1} aria-label="缩小遥感地图">−</button><button onClick={()=>viewport.zoomBy(1.4)} aria-label="放大遥感地图">＋</button><button onClick={viewport.reset}>全貌</button>{selected&&<button onClick={()=>select(selected.pond_id)}>定位选中</button>}{result.can_edit_boundaries&&!drawing&&!editing&&<button disabled={imageError} onClick={beginDrawing}>补画塘界</button>}</div></div>
      {(drawing||editing)&&<div className="rs-draw-help" role="status"><strong>{drawing?`逐点绘制 · 已放置${points.length}个点`:'预览塘界 · 保存后长期保留'}</strong><p>点击落点，拖动平移；也可方向键移动光标、空格落点。至少3点，完成后填写塘口名称。</p><div>{drawing&&<><button disabled={!points.length} onClick={()=>setPoints(p=>p.slice(0,-1))}>撤销末点</button><button disabled={points.length<3} onClick={finish}>完成绘制</button></>}<button disabled={saving} onClick={cancel}>取消补画</button></div></div>}
      <div className="rs-map-stage">{imageError?<p role="alert">影像暂不可用，塘界暂不绘制。</p>:<svg ref={viewport.svg} viewBox={viewport.viewBox} {...viewport.pointerEvents} onClick={drawClick} tabIndex={0} onDragStart={e=>e.preventDefault()} role="img" aria-label="真实卫星影像与累计塘口档案，支持拖动缩放和补画" onKeyDown={e=>{if(!drawing)return;const step=width/viewport.zoom/80;if(['ArrowLeft','ArrowRight','ArrowUp','ArrowDown'].includes(e.key)){e.preventDefault();const [x,y,w,h]=viewport.viewBox.split(' ').map(Number);setCursor(p=>({x:Math.max(Math.max(0,x),Math.min(Math.min(width,x+w),p.x+(e.key==='ArrowRight'?step:e.key==='ArrowLeft'?-step:0))),y:Math.max(Math.max(0,y),Math.min(Math.min(height,y+h),p.y+(e.key==='ArrowDown'?step:e.key==='ArrowUp'?-step:0)))}))}else if(e.key===' '){e.preventDefault();addPoint(cursor.x,cursor.y)}else if(e.key==='Enter'){e.preventDefault();finish()}}}>
        <image href={result.image_url} width={width} height={height} onError={()=>setImageError(true)}/>
        {visible.map(p=><g key={p.pond_id} role="button" tabIndex={p.pond_id===(selected?.pond_id||visible[0]?.pond_id)?0:-1} aria-label={`查看塘口 ${p.display_label}，${p.observation.status==='WATER_OBSERVED'?'本期有水':'本期未有效观测'}`} onClick={()=>{if(!drawing&&!viewport.gestured.current)select(p.pond_id)}} onKeyDown={e=>{if(!drawing&&(e.key==='Enter'||e.key===' ')){e.preventDefault();select(p.pond_id)}}}><path d={p.display_path} className={`rs-water rs-pond-boundary ${p.verification==='CONFIRMED'?'is-confirmed':''} ${p.observation.status!=='WATER_OBSERVED'?'is-unobserved':''} ${selectedId===p.pond_id?'is-selected':''}`} vectorEffect="non-scaling-stroke" fillRule="evenodd"/><title>{p.display_label} · {p.verification==='CONFIRMED'?'塘界已确认':'候选待核验'}</title></g>)}
        {points.length>0&&<polyline className="rs-pond-draft" points={[...points,...(editing?[points[0]]:[])].map(toPixel).map(p=>p.join(',')).join(' ')} fill="none" vectorEffect="non-scaling-stroke"/>}
        {drawing&&<g className="rs-draw-crosshair"><path d={`M${cursor.x-4},${cursor.y}h8 M${cursor.x},${cursor.y-4}v8`} vectorEffect="non-scaling-stroke"/></g>}
      </svg>}</div><div className="rs-map-legend rs-pond-legend"><span><i/>候选待核验</span><span><i/>塘界已确认</span><span><i/>本期未有效观测</span><small>已确认塘界保留 · 拖动/缩放</small></div><p className="rs-image-caption">影像拍摄于 {result.observed_at.slice(0,10)}；灰框为历史塘界，本期未有效观测。{result.credit}</p>
    </section>
    <aside className="rs-details">{intro}<section className="rs-pond-index"><h3>塘口档案</h3><p>{visible.length}处累计档案 · {visible.filter(p=>p.verification==='CONFIRMED').length}处已确认</p><small>原20米主候选统计保持；累计档案含10米辅助及历史候选，不能作为已核实养殖塘数量。</small><label>选择塘口<select aria-label="选择档案塘口" value={selectedId} disabled={drawing||!!editing} onChange={e=>select(e.target.value)}><option value="">点击地图或选择塘口</option>{visible.map(p=><option key={p.pond_id} value={p.pond_id}>{p.display_label} · {p.verification==='CONFIRMED'?'已确认':'待核验'}{p.observation.status!=='WATER_OBSERVED'?' · 本期未有效观测':''}</option>)}</select></label></section>
      {error&&<p className="rs-pond-error" role="alert">{error}</p>}
      {editing&&<section className="rs-pond-editor"><h3>保存补画塘界</h3><label>塘口名称<input maxLength={80} value={label} disabled={saving} onChange={e=>setLabel(e.target.value)}/></label><p>请核对边界。确认塘界不改变样区归属，也不代表已实测校准。</p><button disabled={saving||!label.trim()} onClick={()=>void save()}>{saving?'正在保存…':'保存并确认塘界'}</button></section>}
      {selected&&<><section className="rs-water-detail"><h3>{selected.display_label}</h3><dl><div><dt>塘界核验</dt><dd>{selected.verification==='CONFIRMED'?'塘界已确认 · 长期保留':'候选待核验'}</dd></div><div><dt>本期观测</dt><dd>{observed?'影像当日有水':'本期未有效观测'}</dd></div><div><dt>本期可见水面</dt><dd>{observed?(selected.observation.water_area_m2!/(2000/3)).toFixed(2)+' 亩':'—（不补零）'}</dd></div><div><dt>上次有效观测</dt><dd>{selected.last_observed_at?.slice(0,10)??'尚无有效观测'}</dd></div><div><dt>边界来源</dt><dd>{selected.source==='SATELLITE10'?'10米辅助识别':selected.source==='MANUAL'?'人工补画':selected.source==='SATELLITE_CONFIRMED'?'遥感候选人工确认':'20米主候选'}</dd></div></dl>{!observed&&<p>保留塘界；未识别或观测不足不等同无水、晒塘，也不沿用旧水质值。</p>}{result.can_edit_boundaries&&selected.verification!=='CONFIRMED'&&<button disabled={saving||imageError} onClick={()=>void save(selected)}>{saving?'正在保存…':'确认此塘界'}</button>}</section>
        {observed?<RemoteWaterQuality policy={result.water_quality} feature={{area_m2:selected.observation.screening_area_m2!,water_quality:selected.observation.water_quality??undefined}} candidateCount={visible.length}/>:<section className="rs-water-quality"><h4>水质遥感初筛</h4><p className="rs-quality-label">遥感估算、未实测校准</p><p>数据不足：本期未有效观测，不显示上期估算值。</p></section>}
        <PondHistory datasetId={result.dataset_id} stationId={result.station_id!} pond={selected}/>
        <PondStandards datasetId={result.dataset_id} stationId={result.station_id!} pond={selected} version={version} canEdit={!!result.can_edit_boundaries} onSaved={(profile,v)=>{setVersion(v);setPonds(old=>old.map(p=>p.pond_id===selected.pond_id?{...p,profile}:p))}}/>
      </>}
      <details className="rs-method"><summary>识别方法与依据</summary>{Object.entries(result.method).map(([key,value])=><p key={key}>{value}</p>)}</details>
    </aside>
  </div>
}
