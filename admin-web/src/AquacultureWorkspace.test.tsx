import { RealAquacultureWorkspace } from './RealAquacultureWorkspace'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AquacultureWorkspace } from './AquacultureWorkspace'
import type { Station } from './types'
import { PermissionContext } from './PermissionContext'
import type { FunctionAccess } from './functionPermissions'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station = (id = 's1'): Station => ({ id, code: `station-${id}`, name: `基地${id}`, organization: '华海', status: 'ACTIVE', source: 'ADMIN_MANAGED', freshness: '', gatewayCount: 0, sensorCount: 0 })
const snapshot = (id = 's1') => ({ station_id: id, source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', updated_at: '2026-09-07', scenarios: [{ id: 'active', label: '持续超限' }, { id: 'recovered', label: '稳定恢复' }], units: [{ id: `unit-${id}`, station_id: id, species_id: 'eel', species_name: '黄鳝', unit_name: `水体${id}`, growth_stage: '成鱼', version: 4, rule_version: 2, run_id: 'run1', scenario_id: 'active', rule: { metric_key: 'ph', metric_name: 'pH', unit: '', min: 6.5, max: 8, critical_min: null, critical_max: 8.4, ideal_min: 7, ideal_max: 7.5, duration_seconds: 300, recovery_seconds: 600, margin: .1, basis_note: '企业演示参数' }, metrics: [{ key: 'ph', name: 'pH', unit: '', value: 8.2 }], evaluation: { status: 'active', risk_status: 'active', event_id: 'event1', recovered_at_seconds: null as number | null, last_value: 8.2, elapsed_seconds: 600, transitions: [{ type: 'triggered', at_seconds: 900 }] }, ack: null }] })
const roles = ['PLATFORM_SUPER_ADMIN']
beforeEach(() => { read.mockReset(); mutate.mockReset(); read.mockResolvedValue(snapshot()); mutate.mockResolvedValue({}) })
afterEach(() => vi.unstubAllEnvs())
const mount = (allowed = roles) => render(<AquacultureWorkspace station={station()} roles={allowed} />)
it('读取真实共享接口并标明来源、基地和大屏链接', async () => {
  mount();await screen.findByText('水体s1 · 黄鳝')
  expect(read).toHaveBeenCalledWith('/aquaculture?station_id=s1')
  expect(screen.getByText(/下方旧记录与模拟回放独立显示/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '查看新版基地大屏' })).toHaveAttribute('href', '/screens/base/s1')
  expect(screen.getByText('演示第 900 秒 · 生成预警')).toBeInTheDocument()
})
it('无水体、读取失败及范围不匹配不伪造读数', async () => {
  read.mockResolvedValueOnce({ ...snapshot(), units: [] });mount()
  await screen.findByText('当前基地尚未配置水产演示水体。')
  read.mockResolvedValueOnce(snapshot('wrong'));fireEvent.click(screen.getByText('刷新共享数据'))
  await screen.findByRole('alert');expect(screen.queryByText('水体wrong · 黄鳝')).not.toBeInTheDocument()
})
it('切基地后旧请求返回不会覆盖新基地', async () => {
  let old!: (value: unknown) => void
  read.mockImplementationOnce(() => new Promise(resolve => { old = resolve })).mockResolvedValueOnce(snapshot('s2'))
  const view = mount();view.rerender(<AquacultureWorkspace station={station('s2')} roles={roles} />)
  await screen.findByText('水体s2 · 黄鳝')
  await act(async () => old(snapshot()))
  expect(screen.queryByText('水体s1 · 黄鳝')).not.toBeInTheDocument()
})
it('操作员只能确认，双击不重复写且确认不在本地解除风险', async () => {
  let done!: () => void
  mutate.mockImplementation(() => new Promise<void>(resolve => { done = resolve }))
  mount(['STATION_OPERATOR']);await screen.findByText('水体s1 · 黄鳝')
  expect(screen.queryByText('编辑演示规则')).not.toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('巡检说明'), { target: { value: '安排复测' } })
  const button = screen.getByText('确认并记录巡检');fireEvent.click(button);fireEvent.click(button)
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate).toHaveBeenCalledWith('/aquaculture/unit-s1/ack', 'POST', { event_id: 'event1', note: '安排复测' }, expect.objectContaining({ version: 4, idempotencyKey: expect.any(String) }))
  expect(screen.getByText(/风险状态：持续预警/)).toBeInTheDocument()
  await act(async () => done());await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
})
it('未知结果冻结表单并复用原请求和幂等键', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' });mount();await screen.findByText('水体s1 · 黄鳝')
  fireEvent.change(screen.getByLabelText('共享演示场景'), { target: { value: 'recovered' } });fireEvent.click(screen.getByText('应用场景到大屏'))
  await screen.findByRole('alert');expect(read).toHaveBeenCalledTimes(1)
  expect(screen.getByLabelText('共享演示场景')).toBeDisabled()
  fireEvent.click(screen.getByText('按原内容重试'));await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[0])
})
it('409禁止继续写直到刷新，服务端失败不显示成功', async () => {
  mutate.mockRejectedValue({ reasonCode: 'VERSION_CONFLICT' });mount();await screen.findByText('水体s1 · 黄鳝')
  fireEvent.click(screen.getByText('应用场景到大屏'));await screen.findByText('数据版本已变化，请刷新后核对并重新操作。')
  expect(screen.getByText('应用场景到大屏')).toBeDisabled();expect(read).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('刷新共享数据'));await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  await screen.findByText('水体s1 · 黄鳝');expect(screen.getByText('应用场景到大屏')).toBeEnabled()
})
it('规则只提交可编辑阈值，带当前版本且校验倒置上下限', async () => {
  mount();await screen.findByText('水体s1 · 黄鳝');fireEvent.click(screen.getByText('编辑演示规则'))
  fireEvent.change(screen.getByLabelText('允许下限'), { target: { value: '9' } });fireEvent.click(screen.getByText('保存并应用演示规则'))
  await screen.findByText('下限不能大于上限。');expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('允许下限'), { target: { value: '6' } });fireEvent.click(screen.getByText('保存并应用演示规则'))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const [path, method, body, options] = mutate.mock.calls[0]
  expect(path).toBe('/aquaculture/unit-s1/rule');expect(method).toBe('PATCH');expect(body.min).toBe(6);expect(body).not.toHaveProperty('metric_key');expect(body).not.toHaveProperty('metric_name');expect(options.version).toBe(4)
})
it('只读角色无写入口，已恢复不提供确认', async () => {
  const data = snapshot();data.units[0].evaluation.status = 'recovered';data.units[0].evaluation.recovered_at_seconds = 2400
  read.mockResolvedValue(data);mount(['VIEWER']);await screen.findByText('水体s1 · 黄鳝')
  expect(screen.queryByText('确认并记录巡检')).not.toBeInTheDocument();expect(screen.queryByText('应用场景到大屏')).not.toBeInTheDocument()
})
const readAccess = (codes: string[]): FunctionAccess => ({ surface_mode: 'BACKEND_AND_SCREEN', effective_permissions: ['surface.backend.access', ...codes], route_permissions: [
  { path: '/api/iot/admin/v1/aquaculture', method: 'GET', permission_code: 'alert:read', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/water-monitor', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
  { path: '/api/iot/admin/v1/disease-demo', method: 'GET', permission_code: 'station:read', surface: 'BACKEND' },
] })
it('基地读取权可读水质和病害，未授权的养殖演示不请求也不等待', async () => {
  vi.stubEnv('VITE_DISEASE_DEMO_ENABLED', '1')
  read.mockImplementation(async (path: string) => path.startsWith('/water-monitor') ? {
    station_id: 's1', source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING', version: 0, state_version: 0,
    config: null, candidates: [], metrics: [], readings: [], events: [], checked_at: null, retrieved_at: '2026-10-27T12:00:00Z', evaluation_mode: 'HISTORICAL_ONLY', read_only: true, current_evaluation_enabled: false, poll_seconds: 15,
  } : { station_id: 's1', source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', scenarios: [], states: {} })
  render(<PermissionContext.Provider value={readAccess(['station:read'])}><AquacultureWorkspace station={{ ...station(), source: 'DEVICE' }} roles={['VIEWER']} /></PermissionContext.Provider>)
  await waitFor(() => expect(read).toHaveBeenCalledWith('/water-monitor?station_id=s1'))
  expect(read).toHaveBeenCalledWith('/disease-demo?station_id=s1')
  expect(read).toHaveBeenCalledTimes(2)
  expect(screen.getByText('当前账户未获共享水产演示读取权限。')).toBeInTheDocument()
  expect(screen.queryByText('正在加载模拟回放…')).not.toBeInTheDocument()
  expect(screen.queryByText('配置联调规则')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('只有预警读取权时不读取基地水质或病害接口', async () => {
  vi.stubEnv('VITE_DISEASE_DEMO_ENABLED', '1')
  render(<PermissionContext.Provider value={readAccess(['alert:read'])}><AquacultureWorkspace station={{ ...station(), source: 'DEVICE' }} roles={roles} /></PermissionContext.Provider>)
  await screen.findByText('水体s1 · 黄鳝')
  expect(read).toHaveBeenCalledTimes(1)
  expect(read).toHaveBeenCalledWith('/aquaculture?station_id=s1')
  expect(screen.queryByText('真实水体读数')).not.toBeInTheDocument()
})


it('真实养殖草稿关联批次显示中文状态，未知状态待核对且保留原编号与枚举', async () => {
  const batches = [{ id: 'batch-a', code: 'B_TIMEOUT_01', species: '草鱼', status: 'ACTIVE' }, { id: 'batch-b', code: 'B2', species: '草鱼', status: 'FUTURE_STATE' }, { id: 'batch-c', code: 'B3', species: '草鱼', status: 'constructor' }, { id: 'batch-d', code: 'B4', species: '草鱼', status: '__proto__' }]
  read.mockResolvedValue({ station_id: 's1', checked_at: '2026-10-25T00:00:00Z', ingress: { verified: false }, configs: [], candidates: { batches, sensors: [], metrics: [] } })
  render(<RealAquacultureWorkspace station={station()} roles={roles} />)
  fireEvent.click(await screen.findByRole('button', { name: '新增补充草稿' }))
  expect(screen.getByRole('option', { name: 'B_TIMEOUT_01 · 草鱼 · 进行中' })).toHaveValue('batch-a')
  expect(screen.getByRole('option', { name: 'B2 · 草鱼 · 状态待核对' })).toHaveValue('batch-b')
  expect(screen.getByRole('option', { name: 'B3 · 草鱼 · 状态待核对' })).toHaveValue('batch-c'); expect(screen.getByRole('option', { name: 'B4 · 草鱼 · 状态待核对' })).toHaveValue('batch-d')
  expect(batches.map(b => b.status)).toEqual(['ACTIVE', 'FUTURE_STATE', 'constructor', '__proto__']); expect(mutate).not.toHaveBeenCalled()
})
it.each([['BACKEND_AND_SCREEN',true,true],['SCREEN_ONLY',false,false],['BACKEND_AND_SCREEN',false,false]] as const)('补充草稿仅按原后台入口许可显示生产工作台链接%s/%s',async(mode,backend,visible)=>{
 const access:FunctionAccess={surface_mode:mode,effective_permissions:backend?['surface.backend.access']:[],route_permissions:[]};read.mockResolvedValue({station_id:'s1',checked_at:'2026-11-08T00:00:00Z',ingress:{verified:false},configs:[],candidates:{batches:[],sensors:[],metrics:[]}});window.history.replaceState(null,'','/?workspace=aquacultureReal&station_id=s1&unit_id=pond-a');render(<PermissionContext.Provider value={access}><RealAquacultureWorkspace station={station()} roles={roles}/></PermissionContext.Provider>);await screen.findByRole('heading',{name:'补充配置草稿'});if(visible)expect(screen.getByRole('link',{name:'进入生产工作台'})).toHaveAttribute('href','/?station_id=s1&unit_id=pond-a&workspace=farm');else expect(screen.queryByRole('link',{name:'进入生产工作台'})).not.toBeInTheDocument();expect(mutate).not.toHaveBeenCalled()
})
