import { StrictMode } from 'react'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { adminApi } from './api'
import PondWorkspace from './PondWorkspace'
import PondHistory from './PondHistory'
import PondStandards from './PondStandards'
import { historyValue, type Pond, type PondCheck, type PondHistory as History } from './ponds'
import type { RemoteDetail } from './RemoteSensing'

const pondId='10000000-0000-4000-8000-000000000001',otherId='10000000-0000-4000-8000-000000000002'
const quality={chlorophyll:{status:'ESTIMATED',value:.2,core_pixels:12,valid_pixels:12,reason:null},turbidity:{status:'LOW_CONFIDENCE',value:.04,core_pixels:5,valid_pixels:5,reason:'FEW_VALID_PIXELS'}} as const
const observed={status:'WATER_OBSERVED',observed_at:'2026-10-14T03:00:00Z',water_area_m2:9000,screening_area_m2:12000,water_quality:quality,reason:null} as const
const first:Pond={pond_id:pondId,label:'甲塘',boundary:{type:'Polygon',coordinates:[[[.8,.1],[.9,.1],[.9,.2],[.8,.2],[.8,.1]]]},source:'SATELLITE10',verification:'UNVERIFIED',first_seen_at:'2026-10-10T03:00:00Z',last_observed_at:observed.observed_at,observation:observed}
const second:Pond={...first,pond_id:otherId,label:'乙塘',observation:{...observed,status:'NOT_EFFECTIVELY_OBSERVED',water_area_m2:null,water_quality:null}}
const detail:RemoteDetail={dataset_id:'pinggang-20261014-abcdef12',version:'v',name:'功能验证影像',station_id:'own',association:'TEMPORARY',ownership_status:'UNCONFIRMED',observed_at:observed.observed_at,source:'Sentinel-2 L2A',analysis_pixel_m:20,valid_area_pct:95,candidate_count:0,water_area_mu:0,water_area_m2:0,bbox_wgs84:[0,0,1,1],image_size:[100,100],credit:'Copernicus',image_url:'/image',features:[],method:{},conclusions:[],pond_catalog_version:'pond-catalog-v1',ponds:[first,second],image_bbox_wgs84:[0,0,1,1],boundary_version:0,can_edit_boundaries:true}
const check=(p=first):PondCheck=>({dataset_id:detail.dataset_id,pond_id:p.pond_id,station_id:'own',checked_at:new Date().toISOString(),standard:'GB 11607-1989',source_url:'https://www.mee.gov.cn',profile:{water_type:'UNCONFIRMED',point_id:null},points:[],readings:[],message:'未关联本塘测点'})
const history=(p=first):History=>({dataset_id:detail.dataset_id,pond_id:p.pond_id,station_id:'own',items:[{dataset_id:detail.dataset_id,...p.observation},{dataset_id:'older',...observed,observed_at:'2026-10-10T03:00:00Z'}],next_cursor:null,risk_notes:['仅疑似变化，不是国标超标结论。']})
function mockReads(){return vi.spyOn(adminApi,'read').mockImplementation(async path=>{
  const p=path.includes(otherId)?second:first
  return (path.includes('/pond-history/')?history(p):check(p)) as never
})}
afterEach(()=>{vi.restoreAllMocks();vi.useRealTimers()})

it('keeps an unobserved boundary, shows gaps and never carries old water quality into it',async()=>{
  mockReads();render(<PondWorkspace result={detail} intro={<p>原统计</p>}/>)
  fireEvent.click(screen.getByRole('button',{name:'查看塘口 乙塘，本期未有效观测'}))
  expect(screen.getByText('—（不补零）')).toBeInTheDocument()
  expect(screen.getByText('数据不足：本期未有效观测，不显示上期估算值。')).toBeInTheDocument()
  expect(document.querySelectorAll('.rs-pond-boundary.is-unobserved')).toHaveLength(1)
  expect(await screen.findByRole('img',{name:'可见水面历史趋势，缺测断线'})).toBeInTheDocument()
  expect(historyValue({...observed,dataset_id:'x',status:'NOT_EFFECTIVELY_OBSERVED',water_area_m2:null,water_quality:null},'area')).toBeNull()
  expect(screen.getByText('原统计')).toBeInTheDocument()
})

it('creates three separate unit charts and marks few-sample estimates without inventing concentration',async()=>{
  mockReads();render(<PondHistory datasetId={detail.dataset_id} stationId="own" pond={first}/>)
  expect(await screen.findByRole('img',{name:'叶绿素相关指数历史趋势，缺测断线'})).toBeInTheDocument()
  expect(screen.getByRole('img',{name:'浊度相关反射率历史趋势，缺测断线'})).toBeInTheDocument()
  expect(screen.getByText('%，非NTU')).toBeInTheDocument()
  expect(document.querySelector('circle[fill="var(--rs-amber)"]')).not.toBeNull()
  expect(screen.getByText('仅疑似变化，不是国标超标结论。')).toBeInTheDocument()
})

it('starts keyboard drawing inside the focused edge viewport and keeps the cursor visible after pan',()=>{
  mockReads();render(<PondWorkspace result={detail} intro={null}/>)
  fireEvent.click(screen.getByRole('button',{name:'查看塘口 甲塘，本期有水'}))
  const svg=screen.getByRole('img',{name:'真实卫星影像与累计塘口档案，支持拖动缩放和补画'})
  const [x,y,w,h]=svg.getAttribute('viewBox')!.split(' ').map(Number)
  fireEvent.click(screen.getByRole('button',{name:'补画塘界'}));fireEvent.keyDown(svg,{key:' '})
  const [px,py]=document.querySelector('.rs-pond-draft')!.getAttribute('points')!.split(',').map(Number)
  expect(px).toBeGreaterThanOrEqual(x);expect(px).toBeLessThanOrEqual(x+w)
  expect(py).toBeGreaterThanOrEqual(y);expect(py).toBeLessThanOrEqual(y+h)
  for(let i=0;i<100;i++)fireEvent.keyDown(svg,{key:'ArrowRight'})
  fireEvent.keyDown(svg,{key:' '})
  const end=Number(document.querySelector('.rs-pond-draft')!.getAttribute('points')!.split(' ').at(-1)!.split(',')[0])
  expect(end).toBeLessThanOrEqual(x+w)
  fireEvent.keyDown(svg,{key:'Escape'})
  expect(document.querySelector('.rs-pond-draft')).toBeNull()
  expect(screen.getByRole('button',{name:'补画塘界'})).toBeInTheDocument()
})

it('does not save cancelled drawings and requires an explicit name and save action',()=>{
  mockReads();const mutate=vi.spyOn(adminApi,'mutate')
  render(<PondWorkspace result={detail} intro={null}/>)
  fireEvent.click(screen.getByRole('button',{name:'补画塘界'}))
  fireEvent.click(screen.getByRole('button',{name:'取消补画'}))
  expect(mutate).not.toHaveBeenCalled()
  expect(screen.queryByText('保存补画塘界')).not.toBeInTheDocument()
})

it('retries unknown save outcomes with the same nonce and applies the confirmed boundary under StrictMode',async()=>{
  mockReads();const record={pond_id:first.pond_id,label:first.label,boundary:first.boundary,source:'SATELLITE_CONFIRMED',created_at:'2026-10-16T03:00:00Z'}
  const mutate=vi.spyOn(adminApi,'mutate').mockRejectedValueOnce(new Error('NETWORK')).mockResolvedValueOnce({entry:record,boundary_version:1})
  render(<StrictMode><PondWorkspace result={detail} intro={null}/></StrictMode>)
  fireEvent.click(screen.getByRole('button',{name:'查看塘口 甲塘，本期有水'}))
  fireEvent.click(screen.getByRole('button',{name:'确认此塘界'}))
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button',{name:'确认此塘界'}))
  await screen.findByText('塘界已确认 · 长期保留')
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(mutate.mock.calls[0][3]?.idempotencyKey).toBe(mutate.mock.calls[1][3]?.idempotencyKey)
  expect(screen.queryByRole('button',{name:'确认此塘界'})).not.toBeInTheDocument()
})

it('hides all write controls for a read-only authorized viewer',async()=>{
  mockReads();render(<PondWorkspace result={{...detail,can_edit_boundaries:false}} intro={null}/>)
  fireEvent.click(screen.getByRole('button',{name:'查看塘口 甲塘，本期有水'}))
  expect(screen.queryByRole('button',{name:'补画塘界'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:'确认此塘界'})).not.toBeInTheDocument()
  expect(screen.queryByRole('button',{name:'保存类型与测点'})).not.toBeInTheDocument()
  await act(async()=>{await Promise.resolve()})
})

it('never renders the previous pond history while the next pond response is pending',async()=>{
  let finish:(v:History)=>void=()=>{}
  vi.spyOn(adminApi,'read').mockResolvedValueOnce(history()).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve as typeof finish}))
  const view=render(<PondHistory datasetId={detail.dataset_id} stationId="own" pond={first}/>)
  await screen.findByText('仅疑似变化，不是国标超标结论。')
  view.rerender(<PondHistory datasetId={detail.dataset_id} stationId="own" pond={second}/>)
  expect(screen.queryByText('仅疑似变化，不是国标超标结论。')).not.toBeInTheDocument()
  await act(async()=>finish(history(second)))
  expect(await screen.findByText('仅疑似变化，不是国标超标结论。')).toBeInTheDocument()
})

it('uses an opaque published-history cursor and appends older observations',async()=>{
  const firstPage={...history(),next_cursor:'older-published-id'}
  const older={...history(),items:[{...observed,observed_at:'2026-10-05T03:00:00Z',dataset_id:'earliest'}]}
  const read=vi.spyOn(adminApi,'read').mockResolvedValueOnce(firstPage).mockResolvedValueOnce(older)
  render(<PondHistory datasetId={detail.dataset_id} stationId="own" pond={first}/>)
  fireEvent.click(await screen.findByRole('button',{name:'读取更早观测'}))
  await screen.findByText('观测明细（3期）')
  expect(read.mock.calls[1][0]).toContain('cursor=older-published-id')
})

it('serializes same-pond polling so late normal data cannot overwrite a newer warning',async()=>{
  vi.useFakeTimers()
  let finish:(v:PondCheck)=>void=()=>{}
  const response={...check(),readings:[{metric_code:41206,channel_id:'do',status:'WARNING',value:2.5,unit:'mg/L',message:'低于国标瞬时下限',observed_at:observed.observed_at}]}
  const read=vi.spyOn(adminApi,'read').mockImplementation(()=>new Promise(resolve=>{finish=resolve as typeof finish}))
  render(<PondStandards pond={{...first,verification:'CONFIRMED'}} datasetId={detail.dataset_id} stationId="own" version={0} canEdit={false} onSaved={()=>{}}/>)
  await act(async()=>{vi.advanceTimersByTime(120000)})
  expect(read).toHaveBeenCalledTimes(1)
  await act(async()=>finish(response))
  expect(screen.getByText('国标限值预警')).toBeInTheDocument()
})

it('clears another pond standard results and profile controls before its new response arrives',async()=>{
  vi.spyOn(adminApi,'read').mockResolvedValueOnce({...check(),message:'甲塘独有状态'}).mockImplementationOnce(()=>new Promise(()=>{}))
  const view=render(<PondStandards pond={{...first,verification:'CONFIRMED'}} datasetId={detail.dataset_id} stationId="own" version={0} canEdit onSaved={()=>{}}/>)
  await screen.findByText('甲塘独有状态')
  view.rerender(<PondStandards pond={{...second,verification:'CONFIRMED'}} datasetId={detail.dataset_id} stationId="own" version={0} canEdit onSaved={()=>{}}/>)
  expect(screen.queryByText('甲塘独有状态')).not.toBeInTheDocument()
  expect(within(screen.getByRole('region',{name:'实测国标参考预警'})).getByRole('button',{name:'保存类型与测点'})).toBeDisabled()
})


it('saves an existing timestamped profile repeatedly without sending server-only fields',async()=>{
  const profile={water_type:'FRESH' as const,point_id:null,updated_at:'2026-10-16T03:00:00Z'}
  const pond={...first,verification:'CONFIRMED' as const,profile}
  vi.spyOn(adminApi,'read').mockResolvedValue({...check(pond),profile})
  const mutate=vi.spyOn(adminApi,'mutate').mockResolvedValue({pond_id:pond.pond_id,profile,boundary_version:3})
  const saved=vi.fn()
  const view=render(<PondStandards pond={pond} datasetId={detail.dataset_id} stationId="own" version={2} canEdit onSaved={saved}/>)
  await screen.findByText('未关联本塘测点')
  fireEvent.click(screen.getByRole('button',{name:'保存类型与测点'}))
  await act(async()=>{await Promise.resolve()})
  expect(mutate.mock.calls[0][2]).toEqual({expected_version:2,pond_id:pond.pond_id,water_type:'FRESH',point_id:null})
  view.rerender(<PondStandards pond={pond} datasetId={detail.dataset_id} stationId="own" version={3} canEdit onSaved={saved}/>)
  await screen.findByText('未关联本塘测点')
  fireEvent.click(screen.getByRole('button',{name:'保存类型与测点'}))
  await act(async()=>{await Promise.resolve()})
  expect(mutate.mock.calls[1][2]).toEqual({expected_version:3,pond_id:pond.pond_id,water_type:'FRESH',point_id:null})
})


it('distinguishes same scene-local names from different periods by stable archive suffix',async()=>{
  mockReads()
  const repeated={...second,label:first.label}
  render(<PondWorkspace result={{...detail,ponds:[first,repeated]}} intro={null}/>)
  const selector=screen.getByRole('combobox',{name:'选择档案塘口'})
  expect(within(selector).getByRole('option',{name:'甲塘 · 档案00000001 · 待核验'})).toHaveValue(first.pond_id)
  expect(within(selector).getByRole('option',{name:'甲塘 · 档案00000002 · 待核验 · 本期未有效观测'})).toHaveValue(second.pond_id)
  fireEvent.change(selector,{target:{value:second.pond_id}})
  expect(screen.getByRole('heading',{name:'甲塘 · 档案00000002'})).toBeInTheDocument()
  expect(await screen.findByText('数据不足：本期未有效观测，不显示上期估算值。')).toBeInTheDocument()
  await act(async()=>{await Promise.resolve()})
})
