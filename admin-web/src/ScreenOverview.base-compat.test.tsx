import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import ScreenWorkspace from './ScreenWorkspace'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn() }))
vi.mock('./api', () => ({ adminApi: api }))
beforeEach(() => {
  api.read.mockReset()
  window.history.replaceState({}, '', '/screens/overview')
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ features: Array.from({ length: 34 }, (_, index) => ({
      properties: { name: index ? `地区-${index}` : '广东省' },
      geometry: { type: 'Polygon', coordinates: [[[110, 20], [116, 20], [116, 25], [110, 25], [110, 20]]] },
    })) }),
  }))
})
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals() })
const readingText=(value:string)=>(_:string,node:Element|null)=>node?.tagName==='STRONG'&&node.textContent?.trim()===value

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

it('discovers an automatically published base without a manual reload', async () => {
  vi.useFakeTimers()
  let published=false
  api.read.mockImplementation((path:string) => {
    if(path.startsWith('/screens?'))return Promise.resolve({...{items:[{status:'ACTIVE',station_id:'new',slug:'new',published_revision_id:published?'auto-r1':undefined}],total:1},overview:{items:[{status:'ACTIVE',station_id:'new',station_name:'新水产基地'}],total:1,station_count:1,gateway_count:1,sensor_count:1}})
    if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{status:'ACTIVE',station_id:'new',station_name:'新水产基地'}],total:1,station_count:1,gateway_count:1,sensor_count:1})
    if(path==='/screens/new/bootstrap')return Promise.resolve({revision:{revision_id:'auto-r1'},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]})
    if(path==='/screens/new/snapshot')return Promise.resolve({revision_id:'auto-r1',observations:[{metric_code:41206,value:4.19,unit:'mg/L',observed_at:new Date().toISOString(),source_type:'DEVICE'}]})
    if(path.startsWith('/telemetry/latest?'))return Promise.resolve([])
    return Promise.reject(new Error('unexpected read'))
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try {
    await act(async()=>{await Promise.resolve();await Promise.resolve()})
    expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
    expect(document.querySelectorAll('.command-sensor-value')).toHaveLength(0)
    published=true
    await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(screen.getByText(readingText('4.19 mg/L'))).toBeInTheDocument()
    expect(api.read).toHaveBeenCalledWith('/screens/new/snapshot',expect.any(AbortSignal))
  } finally {view.unmount();vi.useRealTimers()}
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

it('returns a viewer to the authorized directory without fetching the platform wallboard', async () => {
  api.read.mockResolvedValue({items:[],total:0})
  render(<ScreenWorkspace user={{ displayName: '查看者', roles: ['VIEWER'] }} onLogout={vi.fn()} />)
  await waitFor(()=>expect(window.location.pathname).toBe('/screens'))
  expect(api.read).toHaveBeenCalledWith('/screens?limit=2&offset=0')
  expect(api.read.mock.calls.some(([path])=>String(path).includes('limit=100'))).toBe(false)
  expect(document.querySelector('.command-scope-platform')).toBeNull()
})

it('shows sensing only for the selected published base and keeps an empty unpublished selection empty', async () => {
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?')) return Promise.resolve({...{ items: [{status:'ACTIVE', station_id: 'b', slug: 'b' }, {status:'ACTIVE', station_id: 'a', slug: 'a', published_revision_id: 'r' }], total: 2 },overview:{ items: [{status:'ACTIVE', station_id: 'b', station_name: '乙基地', province: '广东省' }, {status:'ACTIVE', station_id: 'a', station_name: '甲基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 }})
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: [{status:'ACTIVE', station_id: 'b', station_name: '乙基地', province: '广东省' }, {status:'ACTIVE', station_id: 'a', station_name: '甲基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 })
    if (path === '/screens/a/bootstrap') return Promise.resolve({ revision: { revision_id: 'r' }, metrics: [{ code: 41301, name: '土壤温度', unit: '℃' }] })
    if (path === '/screens/a/snapshot') return Promise.resolve({ revision_id: 'r', observations: [{ metric_code: 41301, value: 28.7, unit: '℃', observed_at: new Date().toISOString(), source_type: 'DEVICE' }] })
    if(path.startsWith('/telemetry/latest?'))return Promise.resolve([])
    return Promise.reject(new Error('unexpected screen read'))
  })
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  expect(await screen.findByText(readingText('28.7 ℃'))).toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'b' } })
  expect(screen.queryByText(readingText('28.7 ℃'))).not.toBeInTheDocument()
  expect(await screen.findByText('当前基地暂无观测')).toBeInTheDocument()
  expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
  expect(api.read).not.toHaveBeenCalledWith('/screens/b/bootstrap',expect.any(AbortSignal))
})

it('does not show a late response from the previously selected base', async () => {
  let resolveOld: (value: unknown) => void = () => {}
  const oldSnapshot = new Promise(resolve => { resolveOld = resolve })
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?')) return Promise.resolve({...{ items: [{status:'ACTIVE', station_id: 'a', slug: 'a', published_revision_id: 'a-r' }, {status:'ACTIVE', station_id: 'b', slug: 'b', published_revision_id: 'b-r' }], total: 2 },overview:{ items: [{status:'ACTIVE', station_id: 'a', station_name: '甲基地', province: '广东省' }, {status:'ACTIVE', station_id: 'b', station_name: '乙基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 }})
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: [{status:'ACTIVE', station_id: 'a', station_name: '甲基地', province: '广东省' }, {status:'ACTIVE', station_id: 'b', station_name: '乙基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 })
    if (path === '/screens/a/bootstrap') return Promise.resolve({ revision: { revision_id: 'a-r' }, metrics: [{ code: 41301, name: '土壤温度', unit: '℃' }] })
    if (path === '/screens/b/bootstrap') return Promise.resolve({ revision: { revision_id: 'b-r' }, metrics: [{ code: 41206, name: '溶解氧', unit: 'mg/L' }] })
    if (path === '/screens/a/snapshot') return oldSnapshot
    if (path === '/screens/b/snapshot') return Promise.resolve({ revision_id: 'b-r', observations: [{ metric_code: 41206, value: 6.1, unit: 'mg/L', observed_at: new Date().toISOString(), source_type: 'DEVICE' }] })
    if(path.startsWith('/telemetry/latest?'))return Promise.resolve([])
    return Promise.reject(new Error('unexpected screen read'))
  })
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/screens/a/snapshot',expect.any(AbortSignal)))
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'b' } })
  expect(await screen.findByText(readingText('6.1 mg/L'))).toBeInTheDocument()
  resolveOld({ revision_id: 'a-r', observations: [{ metric_code: 41301, value: 28.5, unit: '℃' }] })
  await waitFor(() => expect(screen.queryByText(readingText('28.5 ℃'))).not.toBeInTheDocument())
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

it('keeps a published read failure visible instead of disguising it as demo', async () => {
  api.read.mockImplementation((path:string)=>{
    if(path.startsWith('/screens?'))return Promise.resolve({...{items:[{status:'ACTIVE',station_id:'a',slug:'a',published_revision_id:'r'}],total:1},overview:{items:[{status:'ACTIVE',station_id:'a',station_name:'真实基地',station_type:'AQUACULTURE'}],total:1,station_count:1}})
    if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{status:'ACTIVE',station_id:'a',station_name:'真实基地',station_type:'AQUACULTURE'}],total:1,station_count:1})
    return Promise.reject(new Error('ADMIN_HTTP_504'))
  })
  render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  await screen.findAllByText('本站数据暂不可用，请稍后重试。')
  expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
})

it('never generates readings or curves for an unpublished base with no collected data', async () => {
  api.read.mockImplementation((path:string)=>{
    if(path.startsWith('/screens?'))return Promise.resolve({...{items:[{status:'ACTIVE',station_id:'wuhan',slug:'wuhan'}],total:1},overview:{items:[{status:'ACTIVE',station_id:'wuhan',station_name:'武汉基地',station_type:'AQUACULTURE'}],total:1,station_count:1}})
    if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{status:'ACTIVE',station_id:'wuhan',station_name:'武汉基地',station_type:'AQUACULTURE'}],total:1,station_count:1})
    if(path.startsWith('/telemetry/latest?'))return Promise.resolve([])
    return Promise.reject(new Error('unexpected read'))
  })
  render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  expect(await screen.findByText('当前基地暂无观测')).toBeInTheDocument()
  expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button',{name:'全部指标与趋势'}))
  expect(screen.queryByRole('img',{name:'所选物理通道历史趋势'})).not.toBeInTheDocument()
  expect(screen.queryByText('水温')).not.toBeInTheDocument()
  expect(api.read.mock.calls.some(([path])=>String(path).includes('/series?'))).toBe(false)
  expect(api.read.mock.calls.some(([path])=>String(path).includes('/wuhan/bootstrap'))).toBe(false)
})

it('keeps empty metrics empty while retaining published real alerts and disabled modules',async()=>{
 api.read.mockImplementation((path:string)=>{
  if(path.startsWith('/screens?'))return Promise.resolve({...{items:[{status:'ACTIVE',station_id:'a',slug:'a',published_revision_id:'r',source_type:'DEVICE'}],total:1},overview:{items:[{status:'ACTIVE',station_id:'a',station_name:'真实基地',station_type:'AQUACULTURE'}],total:1,station_count:1}})
  if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{status:'ACTIVE',station_id:'a',station_name:'真实基地',station_type:'AQUACULTURE'}],total:1,station_count:1})
  if(path.endsWith('/bootstrap'))return Promise.resolve({revision:{revision_id:'r',config:{modules:['metrics','alerts']}},metrics:[]})
  if(path.endsWith('/snapshot'))return Promise.resolve({revision_id:'r',observations:[],alerts:[{title:'真实设备离线',severity:'HIGH',status:'OPEN'}],module_status:{metrics:'AVAILABLE',alerts:'AVAILABLE',inspections:'DISABLED'}})
  return Promise.reject(new Error('unexpected read'))
 })
 render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 expect(await screen.findByText('当前基地暂无观测')).toBeInTheDocument()
  expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
 expect(screen.getByText('真实设备离线')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))
 expect(screen.getByText('当前基地未启用历史趋势')).toBeInTheDocument()
})

it('shows ingested data before automatic publication instead of substituting demo',async()=>{
 api.read.mockImplementation((path:string)=>{
  if(path.startsWith('/screens?'))return Promise.resolve({...{items:[{status:'ACTIVE',station_id:'pending',slug:'pending',source_type:'DEVICE'}],total:1},overview:{items:[{status:'ACTIVE',station_id:'pending',station_name:'待发布水产基地',station_type:'AQUACULTURE'}],total:1,station_count:1}})
  if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{status:'ACTIVE',station_id:'pending',station_name:'待发布水产基地',station_type:'AQUACULTURE'}],total:1,station_count:1})
  if(path.startsWith('/telemetry/latest?'))return Promise.resolve([{station_id:'pending',gateway_id:'g',channel_id:'c',metric_code:41206,unit:'mg/L',observed_at:new Date().toISOString(),original:{value_text:'5.37',source_type:'DEVICE',quality:'SUSPECT'}}])
  return Promise.reject(new Error('unexpected read'))
 })
 render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
 expect(await screen.findByText(readingText('5.37 mg/L'))).toBeInTheDocument()
 expect(screen.queryByText(/DEMO 演示模式/)).not.toBeInTheDocument()
 expect(api.read).toHaveBeenCalledWith('/telemetry/latest?station_id=pending&limit=200',expect.any(AbortSignal))
 expect(api.read.mock.calls.some(([path])=>String(path).includes('/pending/bootstrap'))).toBe(false)
})

it('keeps the original five stats and binds remote imagery to the current base through switches and late replies', async () => {
  const bases = [{status:'ACTIVE', station_id: 'own', station_name: '永兴基地', slug: 'own', published_revision_id: 'r' }, {status:'ACTIVE', station_id: 'maoming', station_name: '茂名基地', slug: 'maoming', published_revision_id: 'r' }, {status:'ACTIVE', station_id: 'none', station_name: '无遥感基地', slug: 'none', published_revision_id: 'r' }]
  const remote = (station_id: string, name: string) => ({ dataset_id: station_id, station_id, name, version: 'v1', observed_at: '2026-10-10T03:11:53Z', water_area_mu: 5.4, water_area_m2: 3600, bbox_wgs84: [111.85, 21.68, 111.95, 21.78], image_size: [100, 100], candidate_count: 1, valid_area_pct: 90.8, source: 'Sentinel-2 L2A', analysis_pixel_m: 20, association: 'TEMPORARY', ownership_status: 'UNCONFIRMED', conclusions: ['候选待核验'], credit: 'Copernicus' })
  const own = remote('own', '平冈样区'), maoming = remote('maoming', '电白样区')
  const detail = (summary: ReturnType<typeof remote>) => ({ ...summary, image_url: `/api/iot/admin/v1/remote-sensing/${summary.dataset_id}/image`, features: [{ id: 'water', label: summary.station_id, path: 'M10,10L30,10L30,30Z', area_m2: 3600, area_mu: 5.4 }], method: {} })
  let deliverMaoming: (value: unknown) => void = () => undefined
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?')) return Promise.resolve({...{ items: bases, total: 3 },overview:{ items: bases, total: 3, station_count: 3, gateway_count: 17, sensor_count: 131 }})
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: bases, total: 3, station_count: 3, gateway_count: 17, sensor_count: 131 })
    if (path.endsWith('/bootstrap')) return Promise.resolve({ revision: { revision_id: 'r', config: { modules: [] } } })
    if (path.endsWith('/snapshot')) return Promise.resolve({ revision_id: 'r', observations: [], alerts: [], module_status: { metrics: 'DISABLED' } })
    if (path === '/remote-sensing') return Promise.resolve({ items: [own, maoming] })
    if (path === '/remote-sensing/own') return Promise.resolve(detail(own))
    if (path === '/remote-sensing/maoming') return new Promise(resolve => { deliverMaoming = resolve })
    return Promise.reject(new Error('unexpected read'))
  })
  render(<ScreenWorkspace user={{ displayName: '管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button',{name:'基地感知能力'}))
  await screen.findByText('真实遥感已接入')
  await waitFor(() => expect(document.querySelector('.command-kpis')).toHaveTextContent('本站待处置提醒仅当前选中基地0'))
  const stats = document.querySelector('.command-kpis')!.textContent
  expect([...document.querySelectorAll('.command-kpis article span')].map(item => item.textContent)).toEqual(['授权基地', '已发布大屏', '登记网关', '登记传感器', '本站待处置提醒'])
  expect(stats).toContain('登记网关登记数量，不代表在线17')
  expect(stats).toContain('登记传感器当前页基地档案统计131')
  fireEvent.click(screen.getByRole('button', { name: '查看影像与结论' }))
  fireEvent.click(screen.getByRole('button',{name:'关闭详情，返回大屏'}))
  await waitFor(() => expect(document.querySelector('dialog svg image')).toHaveAttribute('href', '/api/iot/admin/v1/remote-sensing/own/image'))
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'maoming' } })
  expect(screen.getByRole('dialog')).toHaveTextContent('茂名基地')
  expect(document.querySelector('dialog svg image')).toBeNull()
  expect(screen.getByRole('dialog')).not.toHaveTextContent('平冈样区')
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/remote-sensing/maoming'))
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'none' } })
  expect(screen.getByRole('dialog')).toHaveTextContent('无遥感基地')
  expect(screen.getByRole('dialog')).toHaveTextContent('暂无可查看的遥感数据')
  await act(async () => { deliverMaoming(detail(maoming)); await Promise.resolve() })
  expect(document.querySelector('dialog svg image')).toBeNull()
  expect(screen.getByRole('dialog')).not.toHaveTextContent('电白样区')
  expect(screen.queryByText('真实遥感已接入')).not.toBeInTheDocument()
  await waitFor(() => expect(document.querySelector('.command-kpis')!.textContent).toBe(stats))
})

const sensingRemote = {dataset_id:'remote-a',version:'1',name:'甲样区',station_id:'a',association:'TEMPORARY',ownership_status:'UNCONFIRMED',observed_at:'2026-10-10T00:00:00Z',source:'Sentinel-2',analysis_pixel_m:20,valid_area_pct:90,candidate_count:1,water_area_m2:400,water_area_mu:.6,bbox_wgs84:[111,21,112,22],image_size:[100,100],conclusions:[],credit:'Copernicus'}
function sensingDirectory(path:string,revision='r-a') {
  if(path.startsWith('/screens?'))return {...{items:[{status:'ACTIVE',station_id:'a',slug:'a',published_revision_id:revision},{status:'ACTIVE',station_id:'b',slug:'b',published_revision_id:'r-b'}],total:2},overview:{items:[{status:'ACTIVE',station_id:'a',station_name:'甲基地'},{status:'ACTIVE',station_id:'b',station_name:'乙基地'}],total:2,station_count:2,gateway_count:15,sensor_count:130}}
  if(path.startsWith('/screen-overview?'))return {items:[{status:'ACTIVE',station_id:'a',station_name:'甲基地'},{status:'ACTIVE',station_id:'b',station_name:'乙基地'}],total:2,station_count:2,gateway_count:15,sensor_count:130}
  if(path==='/remote-sensing')return {items:[sensingRemote]}
}
const sensingBoot=(id:string,revision='r-'+id)=>({revision:{revision_id:revision,config:{modules:['metrics']}}})
const sensingSnapshot=(id:string)=>({revision_id:'r-'+id,module_status:{metrics:'OK'},observations:(id==='a'?[41301,41201,41101]:[41201]).map(code=>({gateway_id:'g-'+id,channel_id:'c-'+code,metric_code:code,value:20,observed_at:new Date().toISOString(),source_type:'DEVICE',quality:'SUSPECT'}))})
const sensingGroup=()=>{if(!screen.queryByRole('group',{name:'十类感知能力'}))fireEvent.click(screen.getByRole('button',{name:'基地感知能力'}));return screen.getByRole('group',{name:'十类感知能力'})}
const sensingButton=(name:string)=>within(sensingGroup()).getByRole('button',{name:new RegExp('^'+name)})

it('loads sensing in parallel, confirms all categories together, and restores only the revisited base', async()=>{
  let bootReady:(value:unknown)=>void=()=>undefined, snapshotReady:(value:unknown)=>void=()=>undefined
  let bootCalls=0,snapshotCalls=0
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return ++bootCalls===1?new Promise(resolve=>{bootReady=resolve}):new Promise(()=>{})
    if(path==='/screens/a/snapshot')return ++snapshotCalls===1?new Promise(resolve=>{snapshotReady=resolve}):new Promise(()=>{})
    if(path==='/screens/b/bootstrap')return Promise.resolve(sensingBoot('b'))
    if(path==='/screens/b/snapshot')return Promise.resolve(sensingSnapshot('b'))
    return Promise.resolve({items:[]})
  })
  render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  await waitFor(()=>expect(api.read).toHaveBeenCalledWith('/screens/a/snapshot',expect.any(AbortSignal)))
  expect(api.read).toHaveBeenCalledWith('/screens/a/bootstrap',expect.any(AbortSignal))
  sensingGroup()
  expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(2)
  expect(sensingGroup()).toHaveAttribute('aria-busy','true')
  expect(screen.queryByText('真实遥感已接入')).not.toBeInTheDocument()
  await act(async()=>{snapshotReady(sensingSnapshot('a'));await Promise.resolve()})
  await waitFor(()=>expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(6))
  expect(screen.getAllByText('正在读取本站数据…').length).toBeGreaterThan(0)
  await act(async()=>{bootReady(sensingBoot('a'));await Promise.resolve()})
  fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'b'}})
  expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
  expect(sensingButton('遥感')).toHaveAttribute('data-active','false')
  await waitFor(()=>expect(sensingButton('水体')).toHaveAttribute('data-active','true'))
  fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'a'}})
  sensingGroup()
  expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(6)
  expect(sensingGroup()).toHaveAttribute('aria-busy','false')
  expect(screen.getByLabelText('当前页平台基地统计')).toHaveTextContent('登记网关登记数量，不代表在线15')
  expect(screen.getByLabelText('当前页平台基地统计')).toHaveTextContent('登记传感器当前页基地档案统计130')
})

it('keeps confirmed sensing through partial reads, applies new invalidations, and honors confirmed empty data',async()=>{
  vi.useFakeTimers();let phase=0
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return Promise.resolve(sensingBoot('a'))
    if(path==='/screens/a/snapshot'){
      const snapshot=sensingSnapshot('a')
      if(phase===1)return Promise.resolve({...snapshot,observations:[{...snapshot.observations[0],quality:'BAD'}],module_status:{metrics:'PARTIAL_UNAVAILABLE'}})
      if(phase===2)return Promise.resolve({...snapshot,observations:[],module_status:{metrics:'NO_DATA'}})
      return Promise.resolve(snapshot)
    }
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try {
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    phase=1;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('水体')).toHaveAttribute('data-active','true')
    expect(sensingButton('空气')).toHaveAttribute('data-active','true')
    expect(screen.getByText(/保留本基地上次确认/)).toBeInTheDocument()
    phase=2;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('水体')).toHaveAttribute('data-active','false')
    expect(sensingButton('空气')).toHaveAttribute('data-active','false')
    expect(sensingButton('遥感')).toHaveAttribute('data-active','true')
  }finally{view.unmount();vi.useRealTimers()}
})

it('clears confirmed sensing when a delayed denial follows an earlier temporary read failure',async()=>{
  vi.useFakeTimers();let refreshing=false;let deny:(reason:Error)=>void=()=>undefined
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return refreshing?new Promise((_,reject)=>{deny=reject}):Promise.resolve(sensingBoot('a'))
    if(path==='/screens/a/snapshot')return refreshing?Promise.reject(new Error('ADMIN_HTTP_504')):Promise.resolve(sensingSnapshot('a'))
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    refreshing=true;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    await act(async()=>{deny(new Error('ADMIN_HTTP_403'));await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('水体')).toHaveAttribute('data-active','false')
  }finally{view.unmount();vi.useRealTimers()}
})

it('does not relight a cached base from a late snapshot after bootstrap has denied access',async()=>{
  vi.useFakeTimers();let refreshing=false;let late:(value:unknown)=>void=()=>undefined
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return refreshing?Promise.reject(new Error('ADMIN_HTTP_403')):Promise.resolve(sensingBoot('a'))
    if(path==='/screens/a/snapshot')return refreshing?new Promise(resolve=>{late=resolve}):Promise.resolve(sensingSnapshot('a'))
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    refreshing=true;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    await act(async()=>{late(sensingSnapshot('a'));await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
  }finally{view.unmount();vi.useRealTimers()}
})

it('invalidates confirmed sensing when the authorized published revision changes',async()=>{
  vi.useFakeTimers();let revision='r-a'
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path,revision);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return revision==='r-a'?Promise.resolve(sensingBoot('a')):new Promise(()=>{})
    if(path==='/screens/a/snapshot')return revision==='r-a'?Promise.resolve(sensingSnapshot('a')):new Promise(()=>{})
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    revision='r-a-new';await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('遥感')).toHaveAttribute('data-active','false')
    expect(sensingGroup()).toHaveAttribute('aria-busy','true')
  }finally{view.unmount();vi.useRealTimers()}
})

it('does not merge or restore an older capability revision when the directory lags behind the response',async()=>{
  vi.useFakeTimers();let phase=0
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return phase===2?new Promise(()=>{}):Promise.resolve(sensingBoot('a',phase?'r-a-new':'r-a'))
    if(path==='/screens/a/snapshot'){
      if(phase===2)return new Promise(()=>{})
      const snapshot=sensingSnapshot('a')
      return Promise.resolve(phase?{...snapshot,revision_id:'r-a-new',observations:[snapshot.observations[1]],module_status:{metrics:'PARTIAL_UNAVAILABLE'}}:snapshot)
    }
    if(path==='/screens/b/bootstrap')return Promise.resolve(sensingBoot('b'))
    if(path==='/screens/b/snapshot')return Promise.resolve(sensingSnapshot('b'))
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    phase=1;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('空气')).toHaveAttribute('data-active','false')
    expect(sensingButton('水体')).toHaveAttribute('data-active','true')
    fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'b'}})
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    phase=2;fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'a'}})
    sensingGroup()
  expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(2)
    expect(sensingGroup()).toHaveAttribute('aria-busy','true')
  }finally{view.unmount();vi.useRealTimers()}
})

it('ignores an older snapshot after a newer polling round has confirmed empty data',async()=>{
  vi.useFakeTimers();let phase=0;let late:(value:unknown)=>void=()=>undefined
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return phase===1?Promise.reject(new Error('ADMIN_HTTP_504')):Promise.resolve(sensingBoot('a'))
    if(path==='/screens/a/snapshot')return phase===1?new Promise(resolve=>{late=resolve}):Promise.resolve(phase===2?{...sensingSnapshot('a'),observations:[],module_status:{metrics:'NO_DATA'}}:sensingSnapshot('a'))
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    phase=1;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    phase=2;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('水体')).toHaveAttribute('data-active','false')
    await act(async()=>{late(sensingSnapshot('a'));await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    expect(sensingButton('水体')).toHaveAttribute('data-active','false')
    expect(sensingButton('遥感')).toHaveAttribute('data-active','true')
  }finally{view.unmount();vi.useRealTimers()}
})

it('drops a known older revision as soon as a validated newer snapshot arrives even when bootstrap fails',async()=>{
  vi.useFakeTimers();let phase=0;let bootFailure:(reason:Error)=>void=()=>undefined
  api.read.mockImplementation((path:string)=>{
    const directory=sensingDirectory(path);if(directory)return Promise.resolve(directory)
    if(path==='/screens/a/bootstrap')return phase===1?new Promise((_,reject)=>{bootFailure=reject}):phase===2?new Promise(()=>{}):Promise.resolve(sensingBoot('a'))
    if(path==='/screens/a/snapshot')return phase===2?new Promise(()=>{}):Promise.resolve(phase===1?{...sensingSnapshot('a'),revision_id:'r-a-new'}:sensingSnapshot('a'))
    if(path==='/screens/b/bootstrap')return Promise.resolve(sensingBoot('b'))
    if(path==='/screens/b/snapshot')return Promise.resolve(sensingSnapshot('b'))
    return Promise.resolve({items:[]})
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try{
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','true')
    phase=1;await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    await act(async()=>{bootFailure(new Error('ADMIN_HTTP_504'));await Promise.resolve();await Promise.resolve()})
    expect(sensingButton('土壤')).toHaveAttribute('data-active','false')
    fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'b'}})
    await act(async()=>{await Promise.resolve();await Promise.resolve();await Promise.resolve()})
    phase=2;fireEvent.change(screen.getByRole('combobox',{name:'选择基地'}),{target:{value:'a'}})
    sensingGroup()
  expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(2)
  }finally{view.unmount();vi.useRealTimers()}
})
