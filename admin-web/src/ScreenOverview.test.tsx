import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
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
afterEach(() => vi.unstubAllGlobals())

it('discovers an automatically published base without a manual reload', async () => {
  vi.useFakeTimers()
  let published=false
  api.read.mockImplementation((path:string) => {
    if(path.startsWith('/screens?'))return Promise.resolve({items:[{station_id:'new',slug:'new',published_revision_id:published?'auto-r1':undefined}],total:1})
    if(path.startsWith('/screen-overview?'))return Promise.resolve({items:[{station_id:'new',station_name:'新水产基地'}],total:1,station_count:1,gateway_count:1,sensor_count:1})
    if(path==='/screens/new/bootstrap')return Promise.resolve({revision:{revision_id:'auto-r1'},metrics:[{code:41206,name:'溶解氧',unit:'mg/L'}]})
    if(path==='/screens/new/snapshot')return Promise.resolve({revision_id:'auto-r1',observations:[{metric_code:41206,value:4.19,unit:'mg/L',observed_at:new Date().toISOString(),source_type:'DEVICE'}]})
    return Promise.reject(new Error('unexpected read'))
  })
  const view=render(<ScreenWorkspace user={{displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']}} onLogout={vi.fn()}/>)
  try {
    await act(async()=>{await Promise.resolve();await Promise.resolve()})
    expect(screen.getAllByText('该基地大屏尚未发布；不读取本站观测。').length).toBeGreaterThan(0)
    published=true
    await act(async()=>{await vi.advanceTimersByTimeAsync(30000)})
    expect(screen.getByText('4.19 mg/L')).toBeInTheDocument()
    expect(api.read).toHaveBeenCalledWith('/screens/new/snapshot')
  } finally {view.unmount();vi.useRealTimers()}
})

it('uses only the intersected authorized page for the platform wallboard', async () => {
  api.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/screens?')
    ? { items: [{ station_id: 'a', slug: 'a', published_revision_id: 'r' }], total: 1 }
    : { items: [
      { station_id: 'a', station_name: '甲基地', province: '广东省', station_type: 'CROP', latitude: 22.1, longitude: 113.2 },
      { station_id: 'unexpected', station_name: '目录外基地', province: '广东省', latitude: 23, longitude: 114 },
    ], total: 1, station_count: 1, test_station_count: 0, field_station_count: 0,
      unknown_station_count: 1, gateway_count: 1, sensor_count: 2 }))
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  expect(await screen.findByRole('heading', { name: '华海AI农业指挥大屏' })).toBeInTheDocument()
  expect(screen.getByLabelText('当前页平台基地统计')).toHaveTextContent('已发布大屏')
  expect(screen.getByRole('navigation', { name: '已发布基地大屏快捷入口' }).querySelector('a')).toHaveAttribute('href', '/screens/base/a')
  await waitFor(() => expect(document.querySelectorAll('.screen-map-marker')).toHaveLength(1))
  expect(screen.queryByText('目录外基地')).not.toBeInTheDocument()
  expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0')
  expect(api.read).toHaveBeenCalledWith('/screen-overview?limit=100&offset=0')
})

it('does not fetch a platform wallboard for a viewer', () => {
  render(<ScreenWorkspace user={{ displayName: '查看者', roles: ['VIEWER'] }} onLogout={vi.fn()} />)
  expect(screen.getByRole('alert')).toHaveTextContent('无权查看平台总屏')
  expect(api.read).not.toHaveBeenCalled()
})

it('shows sensing only for the selected published base and clears it on an unpublished selection', async () => {
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?')) return Promise.resolve({ items: [{ station_id: 'b', slug: 'b' }, { station_id: 'a', slug: 'a', published_revision_id: 'r' }], total: 2 })
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: [{ station_id: 'b', station_name: '乙基地', province: '广东省' }, { station_id: 'a', station_name: '甲基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 })
    if (path === '/screens/a/bootstrap') return Promise.resolve({ revision: { revision_id: 'r' }, metrics: [{ code: 41301, name: '土壤温度', unit: '℃' }] })
    if (path === '/screens/a/snapshot') return Promise.resolve({ revision_id: 'r', observations: [{ metric_code: 41301, value: 28.7, unit: '℃', observed_at: new Date().toISOString(), source_type: 'DEVICE' }] })
    return Promise.reject(new Error('unexpected screen read'))
  })
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  expect(await screen.findByText('28.7 ℃')).toBeInTheDocument()
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'b' } })
  expect(screen.queryByText('28.7 ℃')).not.toBeInTheDocument()
  expect(screen.getAllByText('该基地大屏尚未发布；不读取本站观测。')[0]).toBeInTheDocument()
  expect(api.read).not.toHaveBeenCalledWith('/screens/b/bootstrap')
})

it('does not show a late response from the previously selected base', async () => {
  let resolveOld: (value: unknown) => void = () => {}
  const oldSnapshot = new Promise(resolve => { resolveOld = resolve })
  api.read.mockImplementation((path: string) => {
    if (path.startsWith('/screens?')) return Promise.resolve({ items: [{ station_id: 'a', slug: 'a', published_revision_id: 'a-r' }, { station_id: 'b', slug: 'b', published_revision_id: 'b-r' }], total: 2 })
    if (path.startsWith('/screen-overview?')) return Promise.resolve({ items: [{ station_id: 'a', station_name: '甲基地', province: '广东省' }, { station_id: 'b', station_name: '乙基地', province: '广东省' }], total: 2, station_count: 2, test_station_count: 0, field_station_count: 0, unknown_station_count: 2, gateway_count: 0, sensor_count: 0 })
    if (path === '/screens/a/bootstrap') return Promise.resolve({ revision: { revision_id: 'a-r' }, metrics: [{ code: 41301, name: '土壤温度', unit: '℃' }] })
    if (path === '/screens/b/bootstrap') return Promise.resolve({ revision: { revision_id: 'b-r' }, metrics: [{ code: 41206, name: '溶解氧', unit: 'mg/L' }] })
    if (path === '/screens/a/snapshot') return oldSnapshot
    if (path === '/screens/b/snapshot') return Promise.resolve({ revision_id: 'b-r', observations: [{ metric_code: 41206, value: 6.1, unit: 'mg/L', observed_at: new Date().toISOString(), source_type: 'DEVICE' }] })
    return Promise.reject(new Error('unexpected screen read'))
  })
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/screens/a/snapshot'))
  fireEvent.change(screen.getByRole('combobox', { name: '选择基地' }), { target: { value: 'b' } })
  expect(await screen.findByText('6.1 mg/L')).toBeInTheDocument()
  resolveOld({ revision_id: 'a-r', observations: [{ metric_code: 41301, value: 28.5, unit: '℃' }] })
  await waitFor(() => expect(screen.queryByText('28.5 ℃')).not.toBeInTheDocument())
})

it('filters companies on the server and exposes a scoped directory link', async () => {
  api.read.mockImplementation((path: string) => Promise.resolve(path.startsWith('/screens?')
    ? { items: [{ station_id: 'a', slug: 'a', organization_id: 'company-a' }], total: 1, filters: { organizations: [{ organization_id: 'company-a', name: '甲公司' }] } }
    : { items: [{ station_id: 'a', station_name: '甲基地' }], total: 1, station_count: 1, gateway_count: 0, sensor_count: 0 }))
  render(<ScreenWorkspace user={{ displayName: '平台管理员', roles: ['PLATFORM_SUPER_ADMIN'] }} onLogout={vi.fn()} />)
  await screen.findByRole('option', { name: '甲公司' })
  fireEvent.change(screen.getByRole('combobox', { name: '筛选公司' }), { target: { value: 'company-a' } })
  await waitFor(() => expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&organization_id=company-a'))
  expect(screen.getByRole('link', { name: '公司基地目录 →' })).toHaveAttribute('href', '/screens?organization_id=company-a')
  expect(screen.queryByRole('link', { name: '进入当前基地大屏 ↗' })).not.toBeInTheDocument()
})

it('offers a company screen using company-filtered protected endpoints for a scoped viewer', async () => {
  window.history.replaceState({}, '', '/screens/company/company-a')
  api.read.mockImplementation((path:string)=>Promise.resolve(path.startsWith('/screens?')?{items:[{station_id:'a',slug:'a',organization_id:'company-a'}],total:1,filters:{organizations:[{organization_id:'company-a',name:'甲公司'}]}}:{items:[{station_id:'a',station_name:'甲基地',province:'广东省'}],total:1,station_count:1,gateway_count:0,sensor_count:0}))
  render(<ScreenWorkspace user={{displayName:'公司用户',roles:['VIEWER']}} onLogout={vi.fn()}/>)
  expect(await screen.findByRole('heading',{name:'甲公司 · 农业指挥大屏'})).toBeInTheDocument()
  expect(api.read).toHaveBeenCalledWith('/screens?limit=100&offset=0&organization_id=company-a')
  expect(api.read).toHaveBeenCalledWith('/screen-overview?limit=100&offset=0&organization_id=company-a')
  expect(screen.queryByRole('combobox',{name:'筛选公司'})).not.toBeInTheDocument()
  expect(screen.queryByRole('link',{name:'平台总屏'})).not.toBeInTheDocument()
})
