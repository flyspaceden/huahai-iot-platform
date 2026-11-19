import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'
import { PermissionContext } from './PermissionContext'
import { pondCatalog,pondCritical,pondIds,pondSnapshot } from './screenPond.fixtures'
import type { ScreenPondCatalog,ScreenPondSnapshot } from './screenPondData'
import type { FunctionAccess } from './functionPermissions'
const api=vi.hoisted(()=>({mode:'api',read:vi.fn()}))
const http=vi.hoisted(()=>({request:vi.fn()}))
vi.mock('./api',()=>({adminApi:api}));vi.mock('./api/http',()=>({request:http.request}))
const access:FunctionAccess={surface_mode:'SCREEN_ONLY',effective_permissions:['surface.screen.access','screen:read'],organization_permissions:[{organization_id:pondIds.organization,surface_mode:'SCREEN_ONLY',effective_permissions:['surface.screen.access','screen:read'],version:1,is_company_permission_owner:false}]}
const owner={displayName:'本地平台管理员',roles:['PLATFORM_SUPER_ADMIN'],functionAccess:access}
let catalogs:Map<string,ScreenPondCatalog>,snapshots:Map<string,ScreenPondSnapshot>,published=true
function makeCatalog(base=pondIds.base){const c=pondCatalog();if(base!==pondIds.base){c.station_id=base;c.scope_fingerprint='b'.repeat(64);c.station={status:'ACTIVE',...c.station,station_id:base,station_name:'本地乙基地'};c.screen={status:'ACTIVE',...c.screen,station_id:base,slug:base,station_name:'本地乙基地'};c.config.title='本地乙塘屏';c.items=[{unit_id:'40000000-0000-4000-8000-000000000003',code:'1',name:'乙1塘'}];c.total=1}return c}
function makeSnapshot(c:ScreenPondCatalog){const s=pondSnapshot();return{...s,viewer_id:c.viewer_id,station_id:c.station_id,scope_fingerprint:c.scope_fingerprint,revision_id:c.revision_id,unit_id:c.items[0].unit_id,unit:c.items[0],alert_page:{...s.alert_page!,items:[]},alerts:[],observations:s.observations.map(row=>({...row,station_id:c.station_id,unit_id:c.items[0].unit_id,value:c.station_id===pondIds.base?'6.25':'8.75'}))}}
function protectedRead(path:string){if(path.startsWith('/screens?'))return Promise.resolve({...{items:[...catalogs.values()].map(c=>({status:'ACTIVE',station_id:c.station_id,organization_id:c.organization_id,station_name:c.station.station_name,slug:c.station_id,published_revision_id:published?c.revision_id:undefined})),total:catalogs.size,filters:{organizations:[{organization_id:pondIds.organization,name:'本地公司'}]}},overview:{items:[...catalogs.values()].map(c=>({status:'ACTIVE',station_id:c.station_id,organization_id:c.organization_id,station_name:c.station.station_name,province:'广东省',source_type:'DEVICE'})),total:catalogs.size,station_count:catalogs.size,gateway_count:17,sensor_count:131}});if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[...catalogs.values()].map(c=>({status:'ACTIVE',station_id:c.station_id,organization_id:c.organization_id,station_name:c.station.station_name,province:'广东省',source_type:'DEVICE'})),total:catalogs.size,station_count:catalogs.size,gateway_count:17,sensor_count:131});if(path==='/remote-sensing')return Promise.resolve({items:[],jobs:[]});return Promise.reject(new Error('unexpected protected read '+path))}
function pondRead(path:string){const base=path.split('/')[2],c=catalogs.get(base);if(!c)return Promise.reject(new Error('SCREEN_NOT_FOUND'));if(path.endsWith('/ponds'))return Promise.resolve(c);if(path.includes('pond-critical-alerts'))return Promise.resolve({...pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??''),...c,items:[],has_more:false,excluded_unit_id:new URLSearchParams(path.split('?')[1]).get('exclude_unit_id'),module_status:'NO_DATA'});if(path.includes('/documents?'))return Promise.resolve({...c,unit_id:path.split('/')[4],read_only:true,items:[],has_more:false,next_cursor:null});if(path.includes('/snapshot'))return Promise.resolve(snapshots.get(base));if(path.includes('/series?'))return Promise.resolve({...c,unit_id:c.items[0].unit_id,items:[],aggregated:false,module_status:'OK',aggregation_method:'LAST_OBSERVATION_PER_BUCKET',sampling:'LAST_OBSERVATION_PER_BUCKET'});return Promise.reject(new Error('unexpected pond read '+path))}
function show(){return render(<PermissionContext.Provider value={access}><ScreenWorkspace user={owner} onLogout={vi.fn()}/></PermissionContext.Provider>)}
async function choose(base=pondIds.base){await waitFor(()=>expect(screen.getByLabelText('选择塘口').querySelector('option[value="'+catalogs.get(base)!.items[0].unit_id+'"]')).not.toBeNull());fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:catalogs.get(base)!.items[0].unit_id}});await act(async()=>{})}
const openSensing=()=>{if(!screen.queryByRole('group',{name:'八类感知能力'}))fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}))}
const sensingButton=(name:string)=>{openSensing();return within(screen.getByRole('group',{name:'八类感知能力'})).getByRole('button',{name:new RegExp('^'+name)})}
it('本塘读取失败时结束感知加载，不把错误一直显示为读取中或保留旧数据',async()=>{
 http.request.mockImplementation(path=>String(path).includes('/snapshot')?Promise.reject(new Error('ADMIN_NETWORK_UNAVAILABLE')):pondRead(path))
 show();await choose();openSensing()
 await waitFor(()=>expect(screen.getByRole('group',{name:'八类感知能力'})).toHaveAttribute('aria-busy','false'))
 expect(sensingButton('水体')).toHaveTextContent('读取暂不可用')
 expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument()
 expect(screen.queryByText(/保留本基地上次确认/)).not.toBeInTheDocument()
})
beforeEach(()=>{window.localStorage.clear();catalogs=new Map([[pondIds.base,makeCatalog()],[pondIds.baseB,makeCatalog(pondIds.baseB)]]);snapshots=new Map([...catalogs].map(([id,c])=>[id,makeSnapshot(c)]));published=true;api.read.mockReset();api.read.mockImplementation(protectedRead);http.request.mockReset();http.request.mockImplementation(pondRead);window.history.replaceState({},'','/screens/overview');vi.stubEnv('VITE_ADMIN_MODE','api');vi.stubGlobal('fetch',vi.fn().mockResolvedValue({ok:true,json:async()=>({features:Array.from({length:34},(_,index)=>({properties:{name:index?`地区-${index}`:'广东省'},geometry:{type:'Polygon',coordinates:[[[110,20],[116,20],[116,25],[110,25],[110,20]]]}}))})}))})
afterEach(()=>{vi.useRealTimers();vi.unstubAllGlobals();vi.unstubAllEnvs()})
it('retains a previously authorized directory on temporary failure, retries, and clears on permission loss', async () => {
  vi.useFakeTimers()
  let failure = ''
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?') || path.startsWith('/screen-overview?')) {
      if (failure) return Promise.reject(new Error(failure))
      return Promise.resolve({...{ items: [{status:'ACTIVE', station_id: 'retry-base', slug: 'retry-base' }], total: 1 },overview:{ items: [{status:'ACTIVE', station_id: 'retry-base', station_name: '重试基地' }], total: 1, station_count: 1 }})
    }
    if (path.startsWith('/telemetry/latest?')) return Promise.resolve([])
    return Promise.reject(new Error('unexpected read'))
  })
  const view = render(<ScreenWorkspace user={{ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()}/>)
  try {
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(screen.getByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).toBeInTheDocument()
    failure = 'ADMIN_HTTP_504'
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(screen.getByText(/目录更新暂未成功/)).toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: '选择基地' })).toHaveValue('retry-base')
    failure = ''
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(screen.queryByText(/目录更新暂未成功/)).not.toBeInTheDocument()
    failure = 'ROLE_FORBIDDEN'
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(screen.queryByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('当前账号没有此项权限')
  } finally { view.unmount(); vi.useRealTimers() }
})

it('automatically recovers an initial timeout without a manual reload', async () => {
  vi.useFakeTimers()
  let available = false
  api.read.mockImplementation((path: string) => {
    if (!available) return Promise.reject(new Error('ADMIN_HTTP_504'))
    if (path.startsWith('/screens?')) return Promise.resolve({...{ items: [], total: 0 },overview:{ items: [], total: 0, station_count: 0 }})
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: [], total: 0, station_count: 0 })
    return Promise.reject(new Error('unexpected read'))
  })
  const view = render(<ScreenWorkspace user={{ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()}/>)
  try {
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(screen.getByRole('alert')).toHaveTextContent('服务暂未响应，正在自动重试。')
    available = true
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(screen.getByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).toBeInTheDocument()
  } finally { view.unmount(); vi.useRealTimers() }
})

it('clears cached authorization when a later 403 follows an earlier 504', async () => {
  vi.useFakeTimers()
  let failure = ''
  api.read.mockImplementation(() => failure ? Promise.reject(new Error(failure)) : Promise.resolve({items:[],total:0,overview:{items:[],total:0,station_count:0}}))
  const view = render(<ScreenWorkspace user={{ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()}/>)
  try {
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(screen.getByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).toBeInTheDocument()
    failure = 'ADMIN_HTTP_504'
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(screen.getByText(/目录更新暂未成功/)).toBeVisible()
    failure = 'ADMIN_HTTP_403'
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(screen.queryByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).toHaveTextContent('当前账号没有此项权限')
  } finally { view.unmount(); vi.useRealTimers() }
})

it('uses only the intersected authorized page for the platform wallboard', async () => {
  api.read.mockImplementation((_path: string) => Promise.resolve({...{ items: [{status:'ACTIVE', station_id: 'a', slug: 'a', published_revision_id: 'r' }], total: 1 },overview:{ items: [
      {status:'ACTIVE', station_id: 'a', station_name: '甲基地', province: '广东省', station_type: 'CROP', latitude: 22.1, longitude: 113.2 },
      {status:'ACTIVE', station_id: 'unexpected', station_name: '目录外基地', province: '广东省', latitude: 23, longitude: 114 },
    ], total: 1, station_count: 1, test_station_count: 0, field_station_count: 0,
      unknown_station_count: 1, gateway_count: 1, sensor_count: 2 }}))
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '华海AI农业物联网 · 指挥大屏' })).toBeInTheDocument()
  expect(screen.getByLabelText('当前页平台基地统计')).toHaveTextContent('已发布大屏')
  expect(screen.getByRole('navigation', { name: '已发布基地大屏快捷入口' }).querySelector('a')).toHaveAttribute('href', '/screens/base/a')
  await waitFor(() => expect(document.querySelectorAll('.screen-map-marker')).toHaveLength(1))
  expect(screen.queryByText('目录外基地')).not.toBeInTheDocument()
  expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&include_overview=true',expect.any(AbortSignal))
})

it('does not fetch a platform wallboard for a viewer', () => {
  render(<ScreenWorkspace user={{ farmEnabled:true, displayName: '查看者', roles: ['VIEWER'] }} onLogout={vi.fn()} />)
  expect(screen.getByRole('alert')).toHaveTextContent('无权查看平台总屏')
  expect(api.read).not.toHaveBeenCalled()
})

it('filters companies on the server and exposes a scoped directory link', async () => {
  api.read.mockImplementation((_path: string) => Promise.resolve({...{ items: [{status:'ACTIVE', station_id: 'a', slug: 'a', organization_id: 'company-a' }], total: 1, filters: { organizations: [{ organization_id: 'company-a', name: '甲公司' }] } },overview:{ items: [{status:'ACTIVE', station_id: 'a', station_name: '甲基地' }], total: 1, station_count: 1, gateway_count: 0, sensor_count: 0 }}))
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  await screen.findByRole('option', { name: '甲公司' })
  fireEvent.change(screen.getByRole('combobox', { name: '筛选公司' }), { target: { value: 'company-a' } })
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&include_overview=true&organization_id=company-a',expect.any(AbortSignal)))
  expect(screen.getByRole('link', { name: '公司基地目录 →' })).toHaveAttribute('href', '/screens?organization_id=company-a')
  expect(screen.queryByRole('link', { name: '进入当前基地大屏 ↗' })).not.toBeInTheDocument()
})

it('offers a company screen using company-filtered protected endpoints for a scoped viewer', async () => {
  window.history.replaceState({}, '', '/screens/company/company-a')
  api.read.mockImplementation((_path:string)=>Promise.resolve({...{items:[{status:'ACTIVE',station_id:'a',slug:'a',organization_id:'company-a'}],total:1,filters:{organizations:[{organization_id:'company-a',name:'甲公司'}]}},overview:{items:[{status:'ACTIVE',station_id:'a',station_name:'甲基地',province:'广东省'}],total:1,station_count:1,gateway_count:0,sensor_count:0}}))
  render(<ScreenWorkspace user={{displayName:'公司用户',roles:['VIEWER']}} onLogout={vi.fn()}/>)
  expect(await screen.findByRole('heading',{name:'甲公司 · 农业指挥大屏'})).toBeInTheDocument()
  expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&include_overview=true&organization_id=company-a',expect.any(AbortSignal))
  expect(screen.queryByRole('combobox',{name:'筛选公司'})).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'平台总屏'})).not.toBeInTheDocument()
})
it('discovers automatic publication without auto-selecting a pond or substituting demo',async()=>{vi.useFakeTimers();published=false;show();await act(async()=>{});expect(http.request).not.toHaveBeenCalled();published=true;await act(async()=>vi.advanceTimersByTimeAsync(30000));expect(screen.getByLabelText('选择塘口')).toHaveValue('');expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});await act(async()=>{});expect(screen.getByRole('button',{name:/查看.*水体测点.*溶解氧 趋势/})).toHaveTextContent('6.25 mg/L');expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument();expect(api.read.mock.calls.every(([path])=>!String(path).includes('telemetry/latest'))).toBe(true)})
it('shows sensing only after manual authorized pond selection and clears it on unpublished base',async()=>{show();await choose();expect(await screen.findByRole('button',{name:/查看.*水体测点.*溶解氧 趋势/})).toHaveTextContent('6.25 mg/L');published=false;fireEvent.change(screen.getByLabelText('选择基地'),{target:{value:pondIds.baseB}});expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()})
it('does not show a late response from the previously selected base',async()=>{let finish!:(v:unknown)=>void;http.request.mockImplementation(path=>String(path).includes('/'+pondIds.base+'/ponds/')?new Promise(resolve=>{finish=resolve}):pondRead(path));show();await choose();await waitFor(()=>expect(finish).toBeTypeOf('function'));fireEvent.change(screen.getByLabelText('选择基地'),{target:{value:pondIds.baseB}});await choose(pondIds.baseB);expect(await screen.findByRole('button',{name:/查看.*水体测点.*溶解氧 趋势/})).toHaveTextContent('8.75 mg/L');await act(async()=>finish({...snapshots.get(pondIds.base)!,observations:[{...snapshots.get(pondIds.base)!.observations[0],value:'999'}]}));expect(screen.queryByText('999 mg/L')).not.toBeInTheDocument()})
it('keeps a published read failure visible instead of disguising it as demo',async()=>{http.request.mockImplementation(path=>String(path).includes('/snapshot')?Promise.reject(new Error('ADMIN_NETWORK_UNAVAILABLE')):pondRead(path));show();await choose();expect(await screen.findAllByText('读取暂未成功，请重试')).not.toHaveLength(0);expect(screen.queryByText(/DEMO/)).not.toBeInTheDocument();expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument()})
it('empty pond metrics never generate demo curves or query legacy production history',async()=>{snapshots.get(pondIds.base)!.observations=[];show();await choose();expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument();expect(http.request.mock.calls.every(([path])=>!String(path).includes('/series?'))).toBe(true);expect(api.read.mock.calls.every(([path])=>!String(path).includes('/series?'))).toBe(true)})
it('empty metrics retain only this pond real alerts while disabled modules stay explicit',async()=>{const s=snapshots.get(pondIds.base)!;s.observations=[];s.alert_page=pondSnapshot().alert_page;s.alerts=pondSnapshot().alerts;catalogs.get(pondIds.base)!.config.modules=['alerts'];s.module_status={...s.module_status,metrics:'DISABLED',devices:'DISABLED',trends:'DISABLED',alerts:'OK'};show();await choose();expect(await screen.findAllByText('溶氧偏低')).not.toHaveLength(0);expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument();expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}));expect(screen.getByText('本塘未启用历史趋势')).toBeVisible()})
it('before publication does not read base telemetry/latest or manufacture a pond',async()=>{published=false;show();await screen.findByRole('heading',{name:'华海AI农业物联网 · 指挥大屏'});expect(screen.getByLabelText('选择塘口')).toBeDisabled();expect(http.request).not.toHaveBeenCalled();expect(api.read.mock.calls.every(([path])=>!String(path).includes('telemetry/latest'))).toBe(true);expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()})
it('keeps base directory stats separate from pond values and public map context',async()=>{show();await choose();expect([...screen.getByLabelText('当前塘口监测概览').querySelectorAll('article span')].map(item=>item.textContent)).toEqual(['测点','通道','网关','探头','活动预警']);expect(screen.getByLabelText('当前塘口监测概览')).toHaveTextContent('活动预警');expect(screen.queryByText('登记网关')).not.toBeInTheDocument();expect(screen.queryByText('登记传感器')).not.toBeInTheDocument();expect(screen.getByText('基地公共地图与遥感')).toBeVisible();expect(screen.getByRole('button',{name:'查看基地遥感'})).toBeVisible();expect(screen.getByRole('region',{name:'传感器最近读数'})).toBeVisible()})
it('loads only one pond snapshot and lights categories together after its valid result',async()=>{let finish!:(v:unknown)=>void;http.request.mockImplementation(path=>String(path).includes('/snapshot')?new Promise(resolve=>{finish=resolve}):pondRead(path));show();await choose();expect(sensingButton('水体')).toHaveAttribute('data-active','false');expect(http.request.mock.calls.filter(([path])=>String(path).includes('/snapshot'))).toHaveLength(1);await act(async()=>finish(snapshots.get(pondIds.base)));expect(sensingButton('水体')).toHaveAttribute('data-active','true');expect(api.read.mock.calls.some(([path])=>String(path).includes('/bootstrap')||String(path).includes('/snapshot'))).toBe(false)})
it('partial reads use only returned pond observations and a confirmed empty clears highlights',async()=>{vi.useFakeTimers();show();await act(async()=>{});fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});await act(async()=>{});expect(sensingButton('水体')).toHaveAttribute('data-active','true');snapshots.get(pondIds.base)!.observations=[];snapshots.get(pondIds.base)!.module_status.metrics='PARTIAL_UNAVAILABLE';await act(async()=>vi.advanceTimersByTimeAsync(5000));expect(sensingButton('水体')).toHaveAttribute('data-active','false');snapshots.get(pondIds.base)!.module_status.metrics='NO_DATA';await act(async()=>vi.advanceTimersByTimeAsync(5000));expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('permission denial clears confirmed sensing rather than restoring an old base cache',async()=>{vi.useFakeTimers();show();await act(async()=>{});fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});await act(async()=>{});expect(sensingButton('水体')).toHaveAttribute('data-active','true');http.request.mockRejectedValue(new Error('SCOPE_FORBIDDEN'));await act(async()=>vi.advanceTimersByTimeAsync(5000));expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('late snapshot cannot relight a pond after a catalog denial',async()=>{let finish!:(v:unknown)=>void;http.request.mockImplementation(path=>String(path).includes('/snapshot')?new Promise(resolve=>{finish=resolve}):pondRead(path));show();await choose();http.request.mockRejectedValue(new Error('SCOPE_FORBIDDEN'));fireEvent.click(screen.getByRole('button',{name:'重新读取'}));await act(async()=>{});await act(async()=>finish(snapshots.get(pondIds.base)));expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('published revision changes invalidate the pond view until current frame revalidates',async()=>{vi.useFakeTimers();show();await act(async()=>{});fireEvent.change(screen.getByLabelText('选择塘口'),{target:{value:pondIds.a}});await act(async()=>{});expect(sensingButton('水体')).toHaveAttribute('data-active','true');const c=catalogs.get(pondIds.base)!;c.revision_id='50000000-0000-4000-8000-000000000002';c.revision.revision_id=c.revision_id;c.screen.published_revision_id=c.revision_id;c.scope_fingerprint='c'.repeat(64);await act(async()=>vi.advanceTimersByTimeAsync(30000));expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('newer snapshot scope cannot be merged into an older directory frame',async()=>{const s=snapshots.get(pondIds.base)!;s.scope_fingerprint='c'.repeat(64);show();await choose();expect(await screen.findAllByText('权限或配置已变化，正在重新读取塘口目录')).not.toHaveLength(0);expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('ignores old pending snapshot after a refreshed round confirms empty data',async()=>{let finish!:(v:unknown)=>void,first=true;http.request.mockImplementation(path=>{if(String(path).includes('/snapshot')&&first){first=false;return new Promise(resolve=>{finish=resolve})}return pondRead(path)});show();await choose();snapshots.get(pondIds.base)!.observations=[];fireEvent.click(screen.getByRole('button',{name:'重新读取'}));await act(async()=>{});await act(async()=>finish(pondSnapshot()));expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('known older data never restores after manual reread of a changed authorized revision',async()=>{show();await choose();expect(await screen.findByRole('button',{name:/查看.*水体测点.*溶解氧 趋势/})).toHaveTextContent('6.25 mg/L');const c=catalogs.get(pondIds.base)!;c.scope_fingerprint='c'.repeat(64);http.request.mockImplementation(path=>String(path).includes('/snapshot')?Promise.reject(new Error('ADMIN_NETWORK_UNAVAILABLE')):pondRead(path));fireEvent.click(screen.getByRole('button',{name:'重新读取'}));await act(async()=>{});expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(sensingButton('水体')).toHaveAttribute('data-active','false')})
it('same-name account replacement clears directory and pond before new actor data',async()=>{const view=show();await choose();expect(await screen.findByRole('button',{name:/查看.*水体测点.*溶解氧 趋势/})).toHaveTextContent('6.25 mg/L');api.read.mockImplementation(()=>new Promise(()=>{}));view.rerender(<PermissionContext.Provider value={access}><ScreenWorkspace user={{...owner}} onLogout={vi.fn()}/></PermissionContext.Provider>);expect(screen.queryByText('6.25 mg/L')).not.toBeInTheDocument();expect(screen.queryByLabelText('选择塘口')).not.toBeInTheDocument();expect(screen.getByRole('status')).toHaveTextContent('正在读取授权基地')})

it('品质弹窗独立显示本塘资料，不被旧检测栏目关闭挡住',async()=>{
 const value=snapshots.get(pondIds.base)!;value.module_status.inspections='DISABLED';catalogs.get(pondIds.base)!.config.modules=['metrics','alerts'];show();await choose();
 fireEvent.click(screen.getByRole('button',{name:'品质与安全检测'}));expect(await screen.findByText('本塘暂无资质或检测资料')).toBeVisible();
 expect(screen.getByText('当前塘口：'+catalogs.get(pondIds.base)!.items[0].name)).toBeVisible();expect(screen.queryByText('本塘未启用此栏目')).not.toBeInTheDocument();expect(screen.queryByText('历史品质记录')).not.toBeInTheDocument();
 expect(http.request.mock.calls.some(([path])=>String(path).includes('/documents?'))).toBe(true)
})
it('现代资料为空仍保留真正的历史检测记录',async()=>{
 const value=snapshots.get(pondIds.base)!;value.module_status.inspections='OK';value.inspections=[{unit_id:pondIds.a,attribution_basis:'LEGACY_CONFIRMED',historical_only:true,read_only:true,control_eligible:false,inspection_id:'d0000000-0000-4000-8000-000000000099',batch_id:'e0000000-0000-4000-8000-000000000099',status:'PASS',finalized_at:'2026-10-20T01:00:00Z',source_type:'LAB'}];show();await choose();
 fireEvent.click(screen.getByRole('button',{name:'品质与安全检测'}));expect(await screen.findByText('本塘暂无资质或检测资料')).toBeVisible();expect(screen.getByText('历史品质记录')).toBeVisible();expect(screen.getByText('检测通过')).toBeVisible()
})
