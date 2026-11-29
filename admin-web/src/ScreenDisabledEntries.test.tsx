import {useEffect} from 'react'
import {act,fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import {beforeEach,expect,it,vi} from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'
import CommandScreen from './CommandScreen'
import {pondCatalog,pondIds} from './screenPond.fixtures'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn(),mutate:vi.fn(),request:vi.fn(),water:vi.fn(),analysis:vi.fn(),poll:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
vi.mock('./api/http',()=>({request:api.request}))
vi.mock('./CommandDiseasePreview',()=>({default:(props:{enabled:boolean})=>{
 api.analysis(props)
 useEffect(()=>{if(!props.enabled)return;api.poll('start');const timer=setInterval(()=>api.poll('tick'),15000);return()=>{clearInterval(timer);api.poll('stop')}},[props.enabled])
 return props.enabled?<div data-testid="analysis-data">已读取的病害分析资料</div>:null
}}))
vi.mock('./RemoteSensing',()=>({default:()=>null,useRemoteCatalog:()=>({items:[],jobs:[],status:'ready'})}))
vi.mock('./WaterMonitor',()=>({useWaterMonitor:(...args:unknown[])=>{api.water(...args);return{snapshot:null,error:'',refresh:vi.fn()}}}))
const admin={displayName:'平台管理员',roles:['PLATFORM_SUPER_ADMIN']}
const entry=(id:string,status:string|undefined,canConfigure=true)=>({station_id:id,organization_id:'company',station_name:id==='off'?'停用基地':'在用基地',slug:id,status,version:2,published_revision_id:'revision-'+id,can_configure:canConfigure,source_type:'DEVICE'})
let entries:ReturnType<typeof entry>[]=[]
function overview(){return{items:entries.map(row=>({station_id:row.station_id,organization_id:row.organization_id,station_name:row.station_name,status:'ACTIVE',source_type:'DEVICE'})),total:entries.length,station_count:entries.length,test_station_count:0,field_station_count:0,unknown_station_count:entries.length,gateway_count:0,sensor_count:0}}
beforeEach(()=>{
 api.read.mockReset();api.mutate.mockReset();api.request.mockReset();api.water.mockReset();api.analysis.mockReset();api.poll.mockReset();window.localStorage.clear();window.history.replaceState({},'','/screens');entries=[entry('off','INACTIVE'),entry('on','ACTIVE')]
 api.read.mockImplementation((path:string)=>{
  if(path.startsWith('/screens?'))return Promise.resolve({items:entries,total:entries.length})
  if(path.startsWith('/screen-overview?'))return Promise.resolve(overview())
  if(path.endsWith('/bootstrap'))return Promise.resolve({revision:{revision_id:'revision-on'},metrics:[],available_channels:[]})
  if(path.endsWith('/snapshot'))return Promise.resolve({revision_id:'revision-on',observations:[],module_status:{}})
  return Promise.resolve([])
 })
})
it('普通目录只给已启用已发布屏入口，停用记录和管理员配置保留',async()=>{
 render(<ScreenWorkspace user={admin} onLogout={vi.fn()}/>)
 const inactive=await screen.findByRole('heading',{name:'停用基地',level:2}),card=inactive.closest('article')!
 expect(within(card).getByText(/已停用 · 已发布/)).toBeVisible()
 expect(within(card).getByRole('link',{name:'配置大屏'})).toHaveAttribute('href','/screen-settings/stations/off')
 expect(within(card).queryByRole('link',{name:'打开基地大屏 →'})).not.toBeInTheDocument()
 expect(document.querySelector('a[href="/screens/base/off"]')).toBeNull()
 expect(document.querySelector('a[href="/screens/base/on"]')).not.toBeNull()
 expect(within(screen.getByRole('navigation',{name:'当前页已发布基地快捷入口'})).getAllByRole('link')).toHaveLength(1)
 expect(entries[0].published_revision_id).toBe('revision-off')
 expect(api.mutate).not.toHaveBeenCalled()
})
it('非管理员可读停用记录，但服务端未授权时没有配置入口',async()=>{
 entries=[entry('off','INACTIVE',false)]
 render(<ScreenWorkspace user={{displayName:'查看成员',roles:['VIEWER']}} onLogout={vi.fn()}/>)
 await screen.findByRole('heading',{name:'停用基地',level:2})
 expect(screen.queryByRole('link',{name:'配置大屏'})).not.toBeInTheDocument()
 expect(document.querySelector('a[href="/screens/base/off"]')).toBeNull()
})
it('基地档案ACTIVE不覆盖大屏INACTIVE，总屏只自动选在用屏并保留停用配置',async()=>{
 window.history.replaceState({},'','/screens/overview')
 render(<ScreenWorkspace user={admin} onLogout={vi.fn()}/>)
 const select=await screen.findByRole('combobox',{name:'选择基地'})
 expect(select).toHaveValue('on')
 expect(screen.getByRole('option',{name:'停用基地 · 已停用'})).toBeInTheDocument()
 await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/screens/on/bootstrap',expect.any(AbortSignal)))
 expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/screens/off/'))).toBe(false)
 expect(document.querySelector('a[href="/screens/base/off"]')).toBeNull()
 fireEvent.change(select,{target:{value:'off'}})
 expect(await screen.findByRole('link',{name:'配置大屏'})).toHaveAttribute('href','/screen-settings/stations/off')
 expect(screen.getAllByText('该基地大屏已停用').length).toBeGreaterThan(0)
 expect(screen.queryByRole('link',{name:'进入当前基地大屏 ↗'})).not.toBeInTheDocument()
 await act(async()=>{})
 expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/screens/off/')||String(path).includes('station_id=off'))).toBe(false)
 expect(api.mutate).not.toHaveBeenCalled()
})
it.each(['INACTIVE',undefined])('仅有%s屏和旧revision时不自动进入或读取，未知状态不默认为安全',async status=>{
 entries=[entry('off',status)]
 window.history.replaceState({},'','/screens/overview')
 render(<ScreenWorkspace user={{...admin,farmEnabled:true}} onLogout={vi.fn()}/>)
 const select=await screen.findByRole('combobox',{name:'选择基地'})
 expect(select).toHaveValue('')
 expect(screen.getByRole('option',{name:'请选择基地'})).toBeInTheDocument()
 expect(screen.getByRole('option',{name:status==='INACTIVE'?'停用基地 · 已停用':'停用基地 · 状态待核对'})).toBeInTheDocument()
 fireEvent.change(select,{target:{value:'off'}})
 await act(async()=>{})
 expect(api.request.mock.calls.some(([path])=>String(path).includes('/screens/off/'))).toBe(false)
 expect(api.read.mock.calls.some(([path])=>String(path).startsWith('/screens/off/')||String(path).includes('station_id=off'))).toBe(false)
 expect(document.querySelector('a[href="/screens/base/off"]')).toBeNull()
 expect(api.water.mock.calls.every(([,enabled])=>enabled===false)).toBe(true)
})
it('普通目录缺失状态即使有revision也不给进入链接',async()=>{
 entries=[entry('off',undefined)]
 render(<ScreenWorkspace user={admin} onLogout={vi.fn()}/>)
 await screen.findByRole('heading',{name:'停用基地',level:2})
 expect(screen.getByText('大屏状态待核对。')).toBeVisible()
 expect(document.querySelector('a[href="/screens/base/off"]')).toBeNull()
})
it('基地直达占位没有screen_status，仍由既有已发布frame API核验',async()=>{
 const frame=pondCatalog();api.request.mockResolvedValue(frame)
 render(<CommandScreen scope="base" title="基地大屏" stations={[{station_id:pondIds.base,station_name:'基地'}]} selectedId={pondIds.base} account={{...admin,farmEnabled:true}} data={null}/>)
 await waitFor(()=>expect(api.request).toHaveBeenCalledWith('/screens/'+pondIds.base+'/ponds',expect.objectContaining({signal:expect.any(AbortSignal)})))
 expect(screen.getByLabelText('选择塘口')).toBeVisible()
})

it.each(['INACTIVE',undefined])('手选%s屏打开病害分析时也不启用独立读取',async status=>{
 entries=[entry('off',status)];window.history.replaceState({},'','/screens/overview')
 render(<ScreenWorkspace user={admin} onLogout={vi.fn()}/>)
 fireEvent.change(await screen.findByRole('combobox',{name:'选择基地'}),{target:{value:'off'}})
 fireEvent.click(screen.getByRole('button',{name:'查看全部预警与处置'}))
 fireEvent.click(screen.getByRole('button',{name:'病害分析'}))
 expect(api.analysis).toHaveBeenCalled()
 expect(api.analysis.mock.calls.at(-1)![0].enabled).toBe(false)
 expect(api.poll).not.toHaveBeenCalled()
 expect(screen.queryByTestId('analysis-data')).not.toBeInTheDocument()
})
it('同一基地的屏从ACTIVE转INACTIVE时退出已开的分析，清旧资料并停止轮询',async()=>{
 vi.useFakeTimers()
 const station={station_id:'off',station_name:'基地',organization_id:'company',source_type:'DEVICE',screen_status:'ACTIVE',published_revision_id:'old-revision'}
 const props={scope:'platform' as const,title:'总屏',stations:[station],selectedId:'off',data:null}
 const view=render(<CommandScreen {...props}/>)
 try{
  fireEvent.click(screen.getByRole('button',{name:'查看全部预警与处置'}))
  fireEvent.click(screen.getByRole('button',{name:'病害分析'}))
  expect(screen.getByTestId('analysis-data')).toBeVisible()
  await act(async()=>{vi.advanceTimersByTime(15000)})
  expect(api.poll.mock.calls.filter(([kind])=>kind==='tick')).toHaveLength(1)
  view.rerender(<CommandScreen {...props} stations={[{...station,screen_status:'INACTIVE',published_revision_id:undefined}]} unavailable="该基地大屏已停用"/>)
  expect(screen.queryByTestId('analysis-data')).not.toBeInTheDocument()
  expect(screen.queryByRole('dialog',{name:'AI预警与处置'})).not.toBeInTheDocument()
  expect(api.poll).toHaveBeenLastCalledWith('stop')
  await act(async()=>{vi.advanceTimersByTime(30000)})
  expect(api.poll.mock.calls.filter(([kind])=>kind==='tick')).toHaveLength(1)
 }finally{view.unmount();vi.useRealTimers()}
})
