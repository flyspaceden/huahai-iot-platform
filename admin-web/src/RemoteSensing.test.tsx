import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import { afterEach, expect, it, vi } from 'vitest'
import { adminApi } from './api'
import RemoteSensingDialog, { useRemoteCatalog, type RemoteJob, type RemoteSummary } from './RemoteSensing'
import ScreenCapabilities from './ScreenCapabilities'
import ScreenMap from './ScreenMap'
import { clusterMapPoints } from './MapViewport'

const summary: RemoteSummary = { dataset_id: 'pinggang', version: 'v1', name: '平冈真实遥感样区', station_id: 'own', association: 'TEMPORARY', ownership_status: 'UNCONFIRMED', observed_at: '2026-10-10T03:11:53Z', source: 'Sentinel-2 L2A', analysis_pixel_m: 20, valid_area_pct: 90.81, candidate_count: 1, water_area_mu: 5.4, water_area_m2: 3600, bbox_wgs84: [111.85,21.68,111.95,21.78], image_size: [100, 100], conclusions: ['影像当日识别有水，候选待核验。'], credit: 'Copernicus Sentinel (2026)' }
const detail = { ...summary, image_url: '/api/iot/admin/v1/remote-sensing/pinggang/image', features: [{ id: 'water-25', label: 'PG-025', path: 'M10,10 L30,10 L30,30 L10,30 Z', area_m2: 3600, area_mu: 5.4, longitude: 111.9, latitude: 21.73, mndwi: .3, status: 'WATER_OBSERVED', verification: 'UNVERIFIED' }], method: { grid: '20 米分析网格，每像元 400 平方米。' } }
afterEach(() => { vi.restoreAllMocks(); vi.unstubAllGlobals();vi.useRealTimers() })

const queued:RemoteJob={job_id:'base-10000000000000000000000000000001',station_id:'own',config_revision:1,ownership_status:'UNCONFIRMED',status:'WAITING_OWNERSHIP',message:'范围归属待平台确认，遥感结果仅管理员可见。',last_checked_at:null,next_check_at:null}
it('shows an enrolled job without lighting data coverage or fetching an absent image',()=>{
  const read=vi.spyOn(adminApi,'read'),open=vi.fn()
  render(<><ScreenCapabilities observations={[]} remoteJob={queued} onOpenRemote={open}/><RemoteSensingDialog stationName="新基地" job={queued} onClose={()=>{}}/></>)
  expect(screen.getByRole('button',{name:/遥感.*归属待确认/})).toHaveAttribute('data-active','false')
  expect(document.querySelector('.screen-capabilities-intro')).toHaveTextContent('当前 0 类')
  expect(screen.getByRole('heading',{name:'新基地 塘面识别'})).toBeInTheDocument()
  expect(document.querySelector('svg image')).toBeNull();expect(read).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button',{name:'查看遥感任务'}));expect(open).toHaveBeenCalledOnce()
})

it('种植基地的弹窗写地块识别',()=>{
  render(<RemoteSensingDialog field stationName="示例果园" job={queued} onClose={()=>{}}/>)
  expect(screen.getByRole('heading',{name:'示例果园 地块识别'})).toBeInTheDocument()
  expect(screen.queryByText(/塘面/)).not.toBeInTheDocument()
})

it('种植基地的弹窗只有卫星图和影像日期，没有水面内容',async()=>{
  vi.spyOn(adminApi,'read').mockResolvedValue({...detail,pond_catalog_version:undefined})
  render(<RemoteSensingDialog field summary={summary} stationName="示例果园" onClose={()=>{}}/>)
  await waitFor(()=>expect(document.querySelector('svg image')).toHaveAttribute('href',detail.image_url))
  expect(screen.getByText(/影像拍摄于 2026-10-10/)).toBeInTheDocument()
  expect(document.querySelector('dialog')).not.toHaveTextContent(/水面|塘|候选/)
  expect(document.querySelector('.rs-water')).toBeNull()
})

it('地块的感知能力里，遥感只写影像日期',()=>{
  render(<ScreenCapabilities remoteField observations={[]} remote={summary} onOpenRemote={()=>{}}/>)
  expect(screen.getByRole('button',{name:/遥感.*卫星影像/})).toHaveTextContent('真实影像 2026-10-10')
  expect(screen.getByRole('button',{name:'查看影像'})).toBeInTheDocument()
  expect(document.querySelector('.rs-capability-summary')).not.toHaveTextContent(/水面|候选/)
})

it('removes another base job while loading a changed catalog scope',async()=>{
  vi.spyOn(adminApi,'read').mockResolvedValueOnce({items:[],jobs:[queued]}).mockImplementationOnce(()=>new Promise(()=>{}))
  function View({scope}:{scope:string}){const result=useRemoteCatalog(true,scope);return <span>{result.jobs.map(job=>job.station_id).join(',')||'no-job'}</span>}
  const view=render(<View scope="company-a"/>);await screen.findByText('own')
  view.rerender(<View scope="company-b"/>);expect(screen.queryByText('own')).not.toBeInTheDocument();expect(screen.getByText('no-job')).toBeInTheDocument()
})

it('keeps coincident and transitive nearby bases individually selectable', () => {
  const points = [{id:'a',x:1,y:1},{id:'b',x:1,y:1},{id:'c',x:15,y:1},{id:'d',x:60,y:1}]
  expect(clusterMapPoints(points,15).map(group=>group.map(point=>point.id))).toEqual([['a','b','c'],['d']])
})

it('locally zooms an overlapping group and opens the selected base, preserving zoom', async () => {
  const features = Array.from({length:34},(_,i)=>({properties:{name:i?'region-'+i:'广东省'},geometry:{type:'Polygon',coordinates:[[[110,20],[116,20],[116,25],[110,25],[110,20]]]}}))
  vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features})}))
  const select=vi.fn(), open=vi.fn()
  render(<ScreenMap scope="platform" onSelect={select} onOpenRemote={open} stations={[{station_id:'a',station_name:'甲基地',latitude:21.73,longitude:111.9},{station_id:'b',station_name:'乙基地',latitude:21.73,longitude:111.9}]}/>)
  const cluster=await screen.findByRole('button',{name:'放大并选择此处 2 个授权基地'})
  const map=screen.getByRole('img',{name:/行政区划地图/}), before=map.getAttribute('viewBox')
  fireEvent.keyDown(cluster,{key:'Enter'})
  expect(map.getAttribute('viewBox')).not.toBe(before)
  const after=map.getAttribute('viewBox')
  fireEvent.click(within(screen.getByRole('region',{name:'重叠基地选择'})).getByRole('button',{name:/乙基地/}))
  expect(select).toHaveBeenCalledWith('b');expect(open).toHaveBeenCalledWith('b')
  expect(screen.queryByRole('region',{name:'重叠基地选择'})).not.toBeInTheDocument()
  expect(map.getAttribute('viewBox')).toBe(after)
})

it('lights remote sensing with authorized real metadata without inventing sensor readings', () => {
  const open=vi.fn()
  render(<ScreenCapabilities observations={[]} remote={summary} onOpenRemote={open}/>)
  const button=screen.getByRole('button',{name:/遥感.*塘面分布/})
  expect(button).toHaveAttribute('data-active','true')
  expect(button).toHaveTextContent('真实影像 2026-10-10')
  expect(screen.getByText('1 处候选 · 5.4 亩可见水面')).toBeInTheDocument()
  fireEvent.click(button);expect(open).toHaveBeenCalledOnce()
  expect(screen.getByRole('button',{name:/水体/})).toHaveAttribute('data-active','false')
})

it('keeps the acquisition date while showing the independent server check and its retained-image reason', () => {
  render(<ScreenCapabilities compact observations={[]} remote={{...summary,automatic_refresh:true,last_checked_at:'2026-10-15T01:30:00Z',next_check_at:'2026-10-20T01:30:00Z',update_status:'NO_USABLE_IMAGE',update_message:'新影像云或覆盖不达标，保留上一期。'}}/>)
  expect(screen.getByText('服务器自动检查 · 每5天')).toBeInTheDocument()
  expect(screen.getByText('新影像云或覆盖不达标，保留上一期。')).toBeInTheDocument()
  expect(screen.getByRole('button',{name:/遥感.*真实影像 2026-10-10/})).toHaveAttribute('data-active','true')
  expect(screen.getByText(/上次 10\/15 09:30.*下次 10\/20 09:30/)).toBeInTheDocument()
})

it('refreshes check status in an open popup without fetching the unchanged image or losing the candidate selection', async()=>{
  const read=vi.spyOn(adminApi,'read').mockResolvedValue(detail)
  const base={...summary,automatic_refresh:true,last_checked_at:'2026-10-15T01:30:00Z',next_check_at:'2026-10-20T01:30:00Z',update_status:'NO_USABLE_IMAGE',update_message:'保留上一期影像。'}
  const view=render(<RemoteSensingDialog summary={base} stationName="示例基地" onClose={()=>{}}/>)
  fireEvent.click(await screen.findByRole('button',{name:'查看候选 PG-025，水面 5.4 亩'}))
  view.rerender(<RemoteSensingDialog summary={{...base,update_status:'FAILED',update_message:'检查失败，保留原影像，稍后自动重试。'}} stationName="示例基地" onClose={()=>{}}/>)
  expect(screen.getByText('检查失败，保留原影像，稍后自动重试。')).toBeInTheDocument()
  expect(screen.getByRole('heading',{name:'候选 PG-025'})).toBeInTheDocument()
  expect(document.querySelector('svg image')).toHaveAttribute('href',detail.image_url)
  expect(read).toHaveBeenCalledTimes(1)
})

it('shows real image date, candidate details and explicit unassessed water quality', async () => {
  vi.spyOn(adminApi,'read').mockResolvedValue(detail)
  const close=vi.fn()
  render(<RemoteSensingDialog summary={summary} stationName="示例基地" onClose={close}/>)
  const water=await screen.findByRole('button',{name:'查看候选 PG-025，水面 5.4 亩'})
  fireEvent.keyDown(water,{key:'Enter'})
  expect(screen.getByRole('heading',{name:'候选 PG-025'})).toBeInTheDocument()
  expect(screen.getByText('未评估')).toBeInTheDocument()
  expect(screen.getByText('区域样区仅平台管理员可见')).toBeInTheDocument()
  expect(document.querySelector('svg image')).toHaveAttribute('href',detail.image_url)
  fireEvent.click(screen.getByRole('button',{name:'关闭遥感弹窗'}));expect(close).toHaveBeenCalledOnce()
})

it('fails closed when an API result belongs to another dataset or image resource', async () => {
  vi.spyOn(adminApi,'read').mockResolvedValue({...detail,station_id:'other',image_url:'https://example.com/image.webp'})
  render(<RemoteSensingDialog summary={summary} stationName="示例基地" onClose={()=>{}}/>)
  await waitFor(()=>expect(screen.getByRole('alert')).toHaveTextContent('当前账号已无查看权限'))
  expect(document.querySelector('svg image')).toBeNull()
  expect(screen.queryByRole('button',{name:/查看候选/})).not.toBeInTheDocument()
})

it('does not show an old dataset while a new selection is loading', async () => {
  const read=vi.spyOn(adminApi,'read').mockResolvedValueOnce(detail).mockImplementationOnce(()=>new Promise(()=>{}))
  const view=render(<RemoteSensingDialog summary={summary} stationName="示例基地" onClose={()=>{}}/>)
  await screen.findByRole('button',{name:/查看候选/})
  view.rerender(<RemoteSensingDialog summary={{...summary,dataset_id:'maoming',station_id:'maoming'}} stationName="茂名基地" onClose={()=>{}}/>)
  expect(screen.queryByRole('button',{name:/查看候选/})).not.toBeInTheDocument()
  expect(document.querySelector('svg image')).toBeNull()
  expect(read).toHaveBeenCalledTimes(2)
})

it('switches water screening with the selected candidate and clears values for insufficient data',async()=>{
  const policy={version:'spectral-screen-v1',label:'遥感估算、未实测校准',pixel_m:20,shore_buffer_m:20,minimum_pixels:9,minimum_valid_fraction:.8,chlorophyll_method:'NDCI_B5_B4',turbidity_method:'RED_REFLECTANCE_PROXY'}
  const estimated={status:'ESTIMATED',value:.2,valid_pixels:25,reason:null}
  const insufficient={status:'DATA_INSUFFICIENT',value:null,valid_pixels:0,reason:'CORE_PIXELS_INSUFFICIENT'}
  vi.spyOn(adminApi,'read').mockResolvedValue({...detail,water_quality:policy,candidate_count:2,features:[
    {...detail.features[0],area_m2:19600,water_quality:{core_pixels:25,chlorophyll:estimated,turbidity:{...estimated,value:.02}}},
    {...detail.features[0],id:'water-26',label:'PG-026',water_quality:{core_pixels:0,chlorophyll:insufficient,turbidity:insufficient}}
  ]})
  render(<RemoteSensingDialog summary={{...summary,candidate_count:2}} stationName="示例基地" onClose={()=>{}}/>)
  const select=await screen.findByRole('combobox',{name:'选择候选塘面'})
  fireEvent.change(select,{target:{value:'water-25'}})
  const panel=within(screen.getByRole('region',{name:'水质遥感初筛'}))
  expect(panel.getByText('0.200')).toBeInTheDocument();expect(panel.getByText('2.00%')).toBeInTheDocument()
  fireEvent.change(select,{target:{value:'water-26'}})
  expect(panel.queryByText('0.200')).not.toBeInTheDocument();expect(panel.queryByText('2.00%')).not.toBeInTheDocument()
  expect(panel.getAllByText('数据不足')).toHaveLength(2)
})

it('removes private remote content after role expiry even when base IDs stay unchanged', async () => {
  vi.useFakeTimers()
  vi.spyOn(adminApi,'read').mockResolvedValueOnce({items:[summary]}).mockResolvedValueOnce(detail).mockResolvedValueOnce({items:[]})
  function ProtectedView(){const catalog=useRemoteCatalog(true,'unchanged-base-ids');return <><span data-testid="remote-light">{catalog.items.length?'on':'off'}</span><RemoteSensingDialog summary={catalog.items[0]} stationName="示例基地" onClose={()=>{}}/></>}
  render(<ProtectedView/>)
  await act(async()=>{await Promise.resolve();await Promise.resolve()})
  expect(screen.getByTestId('remote-light')).toHaveTextContent('on')
  expect(document.querySelector('svg image')).not.toBeNull()
  await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
  expect(screen.getByTestId('remote-light')).toHaveTextContent('off')
  expect(document.querySelector('svg image')).toBeNull()
  expect(screen.queryByRole('button',{name:/查看候选/})).not.toBeInTheDocument()
})

it('keeps confirmed remote state on focus/visibility and coalesces the recheck', async () => {
  let finish: (value: unknown) => void = () => undefined
  let visibility = 'visible'
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility as DocumentVisibilityState)
  const read = vi.spyOn(adminApi, 'read').mockResolvedValueOnce({items:[summary]}).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  function Catalog(){const value=useRemoteCatalog(true,'scope');return <span data-testid="catalog">{value.status}:{value.items.length}</span>}
  render(<Catalog/>)
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1'))
  visibility='hidden';fireEvent(document,new Event('visibilitychange'))
  expect(read).toHaveBeenCalledTimes(1)
  expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1')
  visibility='visible';fireEvent(document,new Event('visibilitychange'));fireEvent(window,new Event('focus'));fireEvent(window,new Event('focus'))
  expect(read).toHaveBeenCalledTimes(2)
  expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1')
  await act(async()=>{finish({items:[summary]});await Promise.resolve()})
  expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1')
})

it('retains a confirmed catalog on a temporary network failure but clears denied data', async () => {
  const read=vi.spyOn(adminApi,'read').mockResolvedValueOnce({items:[summary]}).mockRejectedValueOnce(new Error('ADMIN_HTTP_504')).mockRejectedValueOnce(new Error('ADMIN_HTTP_403'))
  function Catalog(){const value=useRemoteCatalog(true,'scope');return <span data-testid="catalog">{value.status}:{value.items.length}</span>}
  render(<Catalog/>)
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1'))
  fireEvent(window,new Event('focus'))
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('error:1'))
  fireEvent(window,new Event('focus'))
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('error:0'))
  expect(read).toHaveBeenCalledTimes(3)
})

it('clears an auth-changed catalog immediately and rejects the old in-flight result', async () => {
  let oldResult:(value:unknown)=>void=()=>undefined
  let newResult:(value:unknown)=>void=()=>undefined
  let onMessage:((event:MessageEvent)=>void)|null=null
  vi.stubGlobal('BroadcastChannel',class {set onmessage(value:((event:MessageEvent)=>void)|null){onMessage=value} close(){}})
  const read=vi.spyOn(adminApi,'read').mockResolvedValueOnce({items:[summary]}).mockImplementationOnce(()=>new Promise(resolve=>{oldResult=resolve})).mockImplementationOnce(()=>new Promise(resolve=>{newResult=resolve}))
  function Catalog(){const value=useRemoteCatalog(true,'scope');return <span data-testid="catalog">{value.status}:{value.items.length}</span>}
  render(<Catalog/>)
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1'))
  fireEvent(window,new Event('focus'))
  act(()=>{onMessage?.({data:{type:'auth-changed'}} as MessageEvent)})
  expect(screen.getByTestId('catalog')).toHaveTextContent('loading:0')
  expect(read).toHaveBeenCalledTimes(3)
  await act(async()=>{oldResult({items:[summary]});await Promise.resolve();await Promise.resolve()})
  fireEvent(window,new Event('focus'))
  expect(read).toHaveBeenCalledTimes(3)
  expect(screen.getByTestId('catalog')).toHaveTextContent('loading:0')
  await act(async()=>{newResult({items:[]});await Promise.resolve()})
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('ready:0'))
  expect(read).toHaveBeenCalledTimes(3)
})

it('does not reuse a catalog across a changed path or a disabled reader', async () => {
  vi.spyOn(adminApi,'read').mockResolvedValueOnce({items:[summary]}).mockImplementation(()=>new Promise(()=>{}))
  function Catalog({path,enabled=true}:{path:string;enabled?:boolean}){const value=useRemoteCatalog(enabled,'same-scope',path);return <span data-testid="catalog">{value.status}:{value.items.length}</span>}
  const view=render(<Catalog path="/first"/>)
  await waitFor(()=>expect(screen.getByTestId('catalog')).toHaveTextContent('ready:1'))
  view.rerender(<Catalog path="/second"/>)
  expect(screen.getByTestId('catalog')).toHaveTextContent('loading:0')
  view.rerender(<Catalog path="/second" enabled={false}/>)
  expect(screen.getByTestId('catalog')).toHaveTextContent('ready:0')
})

it('pans the full image, places the legend outside it and locates a selected edge candidate',async()=>{
  vi.stubGlobal('PointerEvent',class extends MouseEvent{pointerId:number;pointerType:string;constructor(type:string,options:PointerEventInit={}){super(type,options);this.pointerId=options.pointerId??1;this.pointerType=options.pointerType??'mouse'}})
  vi.spyOn(adminApi,'read').mockResolvedValue(detail)
  render(<RemoteSensingDialog summary={summary} stationName="示例基地" onClose={()=>{}}/>)
  await screen.findByRole('button',{name:/查看候选/})
  const map=screen.getByRole('img',{name:/真实卫星影像/}),initial=map.getAttribute('viewBox')
  fireEvent.pointerDown(map,{pointerId:1,button:0,clientX:50,clientY:50})
  fireEvent.pointerMove(map,{pointerId:1,clientX:65,clientY:55})
  fireEvent.pointerUp(map,{pointerId:1,clientX:65,clientY:55})
  expect(map.getAttribute('viewBox')).not.toBe(initial)
  expect(document.querySelector('.rs-map-stage .rs-map-legend')).toBeNull()
  const path=document.querySelector('.rs-water')!
  Object.defineProperty(path,'getBBox',{value:()=>({x:10,y:75,width:8,height:5})})
  fireEvent.change(screen.getByRole('combobox',{name:'选择候选塘面'}),{target:{value:'water-25'}})
  expect(map.getAttribute('viewBox')).toBe('-10.0 53.5 48.0 48.0')
  expect(path).toHaveClass('is-selected')
  expect(screen.getByText('遥感估算、未实测校准')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:'全貌'}));expect(map.getAttribute('viewBox')).toBe(initial)
  fireEvent.click(screen.getByRole('button',{name:'定位选中'}));expect(map.getAttribute('viewBox')).toBe('-10.0 53.5 48.0 48.0')
})

it('遥感弹层挂在 body 上：带上大屏的模式和配色方案，暗色底面与大屏同一色相', () => {
  render(<RemoteSensingDialog stationName="新基地" job={queued} onClose={()=>{}} appearance="dark" theme="ocean"/>)
  const dialog = document.querySelector('dialog.rs-dialog')!
  expect(dialog).toHaveClass('sc-portal', 'appearance-dark', 'command-theme-ocean')
  const css = readFileSync('src/screen-tokens.css', 'utf8')
  for (const theme of ['ocean', 'slate']) expect(css).toMatch(new RegExp(`\\.sc-portal\\.appearance-dark\\.command-theme-${theme}\\s*\\{`))
})

it('不在大屏里（没有模式）时不带大屏令牌类', () => {
  render(<RemoteSensingDialog stationName="新基地" job={queued} onClose={()=>{}} theme="ocean"/>)
  expect(document.querySelector('dialog.rs-dialog')).not.toHaveClass('sc-portal')
  expect(document.querySelector('dialog.rs-dialog')).not.toHaveClass('command-theme-ocean')
})
