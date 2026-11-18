import type {ReactNode} from 'react'
import {act,fireEvent,render,screen,within} from '@testing-library/react'
import {beforeEach,expect,it,vi} from 'vitest'
import ScreenOverview from './ScreenOverview'
const api=vi.hoisted(()=>({read:vi.fn(),full:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}))
vi.mock('./CommandScreen',()=>({pondScreenEnabled:()=>true,default:(props:Record<string,unknown>)=>{api.full(props);return <main data-testid="complete-overview"><h1>{String(props.title)}</h1><div>{props.navigation as ReactNode}</div><div>{props.stats as ReactNode}</div><section>{(props.stations as Array<{station_id:string;station_name:string}>).map(row=><span key={row.station_id}>{row.station_name}</span>)}</section>{props.footer as ReactNode}</main>}}))
const companies=[{organization_id:'a',name:'甲公司'},{organization_id:'b',name:'乙公司'}]
const item=(id='a')=>({station_id:id,organization_id:id,station_name:id==='a'?'甲基地':'乙基地',slug:id,published_revision_id:'r-'+id,status:'ACTIVE'})
const summary=(id='a',total=1)=>({items:[{...item(id),station_name:id==='a'?'甲基地完整资料':'乙基地完整资料',latitude:22.5,longitude:113.2}],total,station_count:1,test_station_count:0,field_station_count:0,unknown_station_count:1,gateway_count:3,sensor_count:4})
const directory=(id='a',total=1)=>({items:[item(id)],total,overview:summary(id,total),filters:{organizations:companies}})
function deferred<T>(){let resolve!:(value:T)=>void,reject!:(reason:Error)=>void;const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no});return{promise,resolve,reject}}
beforeEach(()=>{api.read.mockReset();api.full.mockClear()})
it('一次原子目录同时提供概览，不再发送第二个总览请求',async()=>{
 api.read.mockResolvedValue(directory())
 render(<ScreenOverview/>)
 expect(await screen.findByTestId('complete-overview')).toBeVisible()
 expect(api.read).toHaveBeenCalledTimes(1)
 expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&include_overview=true',expect.any(AbortSignal))
 expect(screen.getByRole('link',{name:'甲基地完整资料 ↗'})).toHaveAttribute('href','/screens/base/a')
})
it('请求尚未返回时显示读取状态，不生成空地图或虚构统计',async()=>{
 api.read.mockImplementation(()=>new Promise(()=>{}))
 render(<ScreenOverview/>)
 expect(screen.getByRole('status')).toHaveTextContent('正在读取授权基地')
 expect(api.full).not.toHaveBeenCalled()
 expect(api.read).toHaveBeenCalledTimes(1)
})
it('已授权目录缺少附加概览时保留基地入口，不构造地图或统计',async()=>{
 api.read.mockResolvedValue({...directory(),overview:undefined})
 render(<ScreenOverview/>)
 expect(await screen.findByText('总览暂未读取，可先进入基地大屏')).toBeVisible()
 expect(screen.getByRole('link',{name:'甲基地 ↗'})).toHaveAttribute('href','/screens/base/a')
 expect(api.full).not.toHaveBeenCalled()
 expect(screen.queryByLabelText('当前页平台基地统计')).not.toBeInTheDocument()
})
it('原子目录403不显示基地入口、公司选项或旧统计',async()=>{
 api.read.mockRejectedValue(new Error('ADMIN_HTTP_403'))
 render(<ScreenOverview/>)
 expect(await screen.findByRole('alert')).toHaveTextContent('当前账号没有此项权限')
 expect(screen.queryByRole('link',{name:'甲基地 ↗'})).not.toBeInTheDocument()
 expect(screen.queryByRole('combobox',{name:'筛选公司'})).not.toBeInTheDocument()
 expect(api.full).not.toHaveBeenCalled()
})
it('切公司取消旧目录，旧返回不能串入新公司的目录',async()=>{
 const old=deferred<ReturnType<typeof directory>>()
 const signals:AbortSignal[]=[]
 api.read.mockImplementation((path:string,signal:AbortSignal)=>{signals.push(signal);return new URLSearchParams(path.split('?')[1]).get('organization_id')==='b'?old.promise:Promise.resolve(directory())})
 render(<ScreenOverview/>)
 await screen.findByTestId('complete-overview')
 fireEvent.change(screen.getByRole('combobox',{name:'筛选公司'}),{target:{value:'b'}})
 expect(signals[0].aborted).toBe(true)
 expect(screen.queryByTestId('complete-overview')).not.toBeInTheDocument()
 expect(screen.queryByText('甲基地完整资料')).not.toBeInTheDocument()
 await act(async()=>old.resolve(directory('b')))
 expect(await screen.findByText('乙基地完整资料')).toBeVisible()
 expect(screen.queryByText('甲基地完整资料')).not.toBeInTheDocument()
})
it('原公司卸载后的迟到结果不能覆盖新公司当前目录',async()=>{
 const late=deferred<ReturnType<typeof directory>>()
 api.read.mockImplementation((path:string)=>new URLSearchParams(path.split('?')[1]).get('organization_id')==='b'?late.promise:Promise.resolve(directory()))
 const view=render(<ScreenOverview key="b" organizationId="b"/>)
 view.rerender(<ScreenOverview key="a" organizationId="a"/>)
 expect(await screen.findByText('甲基地完整资料')).toBeVisible()
 await act(async()=>late.resolve(directory('b')))
 expect(screen.getByText('甲基地完整资料')).toBeVisible()
 expect(screen.queryByText('乙基地完整资料')).not.toBeInTheDocument()
})
it('两份同页总数相符才生成总屏，概要中的目录外基地不进入地图',async()=>{
 const packet=directory();packet.overview.items.push({...item('outside'),station_name:'目录外基地',latitude:0,longitude:0})
 api.read.mockResolvedValue(packet)
 render(<ScreenOverview/>);await screen.findByTestId('complete-overview')
 const props=api.full.mock.calls.at(-1)![0]
 expect(props.stations).toEqual([{...packet.overview.items[0],screen_status:'ACTIVE',source_type:undefined,can_configure:undefined}])
 expect(within(screen.getByLabelText('当前页平台基地统计')).getByText('当前页 / 共 1 个')).toBeVisible()
 expect(screen.queryByText('目录外基地')).not.toBeInTheDocument()
})
it('原子响应的目录与概览总数不符时仅保留已授权入口',async()=>{
 api.read.mockResolvedValue({...directory(),overview:summary('a',2)})
 render(<ScreenOverview/>)
 expect(await screen.findByText('总览暂未读取，可先进入基地大屏')).toBeVisible()
 expect(screen.getByRole('link',{name:'甲基地 ↗'})).toBeVisible()
 expect(api.full).not.toHaveBeenCalled()
})
it('附加概览损坏时已授权目录仍可进入，不展示错误统计',async()=>{
 api.read.mockResolvedValue({...directory(),overview:{...summary(),items:null}})
 render(<ScreenOverview/>)
 expect(await screen.findByRole('link',{name:'甲基地 ↗'})).toBeVisible()
 expect(api.full).not.toHaveBeenCalled()
})
it('停用大屏保留已发布修订也不生成快捷入口',async()=>{
 const packet=directory();packet.items.push({...item('b'),status:'INACTIVE'});packet.overview.total=2;packet.total=2
 api.read.mockResolvedValue(packet)
 render(<ScreenOverview/>);await screen.findByTestId('complete-overview')
 expect(screen.getByRole('link',{name:'甲基地完整资料 ↗'})).toBeVisible()
 expect(screen.queryByRole('link',{name:'乙基地 ↗'})).not.toBeInTheDocument()
})
