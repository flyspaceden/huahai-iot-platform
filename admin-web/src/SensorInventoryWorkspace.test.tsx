import {PermissionContext} from './PermissionContext'
import {initialAccess} from './test/sensorInitializationFixtures'
import {PondTestBoundary,renderPond as render} from './test/pondScope'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import SensorInventoryWorkspace, { currentSensorReading } from './SensorInventoryWorkspace'
import type { AdminSnapshot, Gateway, Station } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 's1', code: 'S1', organizationId: 'o1', name: '阳江', organization: '华海', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 2 }
const gateway: Gateway = { id: 'g1', code: 'G1', name: '阳江盒子', stationId: 's1', stationCode: 'S1', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'DEVICE' }
const template = { template_id: 'soil', version: 1, source_ref: 'manual', blocks: [{ block_id: 'both', function: 3, start: 0, count: 2 }], outputs: ['temp', 'water'].map((channel_key, i) => ({ channel_key, metric_code: 41301 + i, unit: i ? '%VWC' : '℃', block_id: 'both', register_offset: i, data_type: 'u16', byte_order: 'AB', scale: .1, offset: 0, reject_negative: false })) }
const device = { asset_id: 'new-soil', point_id: 'p1', bus_id: 'rs485-1', modbus_address: 5, interval_seconds: 30, enabled: true, template, channels: ['temp', 'water'].map(channel_key => ({ channel_id: channel_key, channel_key, binding_revision: 2, enabled: true })) }
const config = { node_id: 'node', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [device, { ...device, asset_id: 'retired', point_id: 'p0', enabled: false, modbus_address: 1, channels: [] }] }
const state = { payload: JSON.stringify(config), desired_revision: 13, reported_revision: 13, sync_status: 'APPLIED', node_id: 'node', binding_current: true }
const reading = { channel_id: 'temp', asset_id: 'new-soil', point_id: 'p1', binding_revision: 2, config_revision: 13, observed_at_ms: Date.now(), value: 25, unit: '℃', quality: 'SUSPECT', calibration_state: 'UNVERIFIED' }
const data = { stations: [station], gateways: [gateway], sensors: [{ code: 'legacy-soil', stationCode: 'S1', metric: '旧土壤温度', value: '28.5', rawStatus: 'INACTIVE', status: '停用', source: 'DEVICE' }], organizations: [], batches: [], protocolMetrics: [{ code: '41301', name: '土壤温度', unit: '℃' }, { code: '41302', name: '土壤湿度', unit: '%VWC' }] } as unknown as AdminSnapshot
const renderInventory = (roles = ['PLATFORM_SUPER_ADMIN']) => render(<SensorInventoryWorkspace station={station} data={data} roles={roles} onRefresh={vi.fn()} />)
it('停用视图允许相同绑定的最后历史采样，当前视图不使用旧版本值', () => {
  const pack = { gateway, snapshot: state, config, readings: [{ ...reading, config_revision: 12 }], runtime: { app_version: '1.0.6', queue_pending: 0, clock_valid: true, reported_at: null, channels: [] } }
  expect(currentSensorReading(pack, device, device.channels[0])).toBeUndefined()
  expect(currentSensorReading(pack, device, device.channels[0], true)?.config_revision).toBe(12)
  expect(currentSensorReading(pack, { ...device, point_id: 'another' }, device.channels[0], true)).toBeUndefined()
})
beforeEach(() => {
  mutate.mockReset().mockResolvedValue({ added: [], changed: ['new-soil'], removed: [] })
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.split('?')[0].endsWith('/configuration') ? state : path.includes('sensor-model') ? { published: [{ organization_id: 'o1', model_name: '五插针', template }] } : path.includes('measurement-points') ? [{ point_id: 'p1', name: '新探头测点' }, { point_id: 'p0', name: '淘汰探头' }] : path.includes('channel-telemetry') ? [reading, { ...reading, channel_id: 'water', value: 100, unit: '%VWC' }, { ...reading, config_revision: 12, value: 999, observed_at_ms: Date.now() + 1000 }] : { channels: [{ channel_id: 'temp', status: 'OK' }] }))
})
it('一个多指标探头只占一行，默认隐藏停用与旧版档案，拒绝其他版本的读数', async () => {
  renderInventory()
  expect(await screen.findByText('1 只当前探头')).toBeInTheDocument()
  expect(screen.getByText('土壤温度：25 ℃')).toBeInTheDocument()
  expect(screen.getByText('土壤湿度：100 %VWC')).toBeInTheDocument()
  expect(screen.queryByText('旧土壤温度')).not.toBeInTheDocument()
  expect(screen.queryByText('淘汰探头')).not.toBeInTheDocument()
  expect(screen.queryByText(/999/)).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('tab', { name: '停用探头' }))
  expect(screen.getByText('淘汰探头')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('tab', { name: '旧版档案' }))
  expect(screen.getByText('旧土壤温度')).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: '历史记录值' })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '新建传感器' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '打开当前塘采集配置' }))
  expect(screen.getByRole('button', { name: '编辑采集配置' })).toBeEnabled()
  expect(mutate).not.toHaveBeenCalled()
})
it('编辑使用现有配置接口和期望版本，修改周期不写旧档案或硬件地址', async () => {
  renderInventory()
  fireEvent.click(await screen.findByRole('button', { name: '编辑采集配置' }))
  fireEvent.change(screen.getByLabelText('采样周期（秒）'), { target: { value: '60' } })
  fireEvent.click(screen.getByRole('button', { name: '检查变更' }))
  await screen.findByText('变更核对')
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  await screen.findByText(/采集配置已保存/)
  const call = mutate.mock.calls.find(c => c[0] === '/gateways/g1/configuration')!
  expect(call[2].expected_revision).toBe(13)
  expect(call[2].desired.devices.find((d: typeof device) => d.asset_id === 'new-soil')).toMatchObject({ interval_seconds: 60, modbus_address: 5, enabled: true })
  expect(mutate.mock.calls.every(c => !String(c[0]).startsWith('/sensors/'))).toBe(true)
})
it('只读账号不能编辑，读取失败显示错误而非假称没有探头', async () => {
  renderInventory(['VIEWER'])
  expect(await screen.findByRole('button', { name: '编辑采集配置' })).toBeDisabled()
  expect(screen.queryByRole('button', { name: '新增传感器' })).not.toBeInTheDocument()
})
it('归属已变化的网关不展示旧基地配置或读数', async () => {
  const original = read.getMockImplementation()!
  read.mockImplementation(path => path.split('?')[0].endsWith('/configuration') ? Promise.resolve({ ...state, binding_current: false }) : original(path))
  renderInventory()
  await screen.findByRole('alert')
  expect(screen.queryByText('新探头测点')).not.toBeInTheDocument()
  expect(screen.queryByText('土壤温度：25 ℃')).not.toBeInTheDocument()
})
it('切换基地后丢弃原基地延迟返回的探头', async () => {
  const original = read.getMockImplementation()!
  let resolve!: (value: typeof state) => void
  read.mockImplementation(path => path.split('?')[0] === '/gateways/g1/configuration' ? new Promise(r => { resolve = r }) : original(path))
  const ui = renderInventory()
  await waitFor(() => expect(resolve).toBeDefined())
  const next = { ...station, id: 's2', code: 'S2' }
  ui.rerender(<SensorInventoryWorkspace station={next} data={data} roles={['VIEWER']} onRefresh={vi.fn()} />)
  await act(async () => resolve(state))
  expect(screen.queryByText('新探头测点')).not.toBeInTheDocument()
  expect(screen.queryByText('土壤温度：25 ℃')).not.toBeInTheDocument()
})
it('只有新增探头权限可跳窄向导，不读取旧配置或落入完整CollectionEditor',async()=>{
 const add=vi.fn();render(<PermissionContext.Provider value={initialAccess}><PondTestBoundary><SensorInventoryWorkspace station={station} data={data} roles={['VIEWER']} onRefresh={vi.fn()} onAdd={add}/></PondTestBoundary></PermissionContext.Provider>)
 await screen.findByText('当前账号无权查看现有探头');fireEvent.click(screen.getByRole('button',{name:'新增传感器'}));expect(add).toHaveBeenCalledOnce();expect(read).not.toHaveBeenCalled();expect(mutate).not.toHaveBeenCalled();expect(screen.queryByText(/0 只当前探头/)).not.toBeInTheDocument();expect(screen.queryByRole('button',{name:'编辑采集配置'})).not.toBeInTheDocument()
})
it('搜索未命中明确说明筛选结果，不误称现场没有探头',async()=>{
 renderInventory();await screen.findByText('1 只当前探头');fireEvent.change(screen.getByLabelText('搜索探头'),{target:{value:'不存在'}});expect(screen.getByText('未找到匹配的探头，请调整搜索。')).toBeVisible();expect(screen.queryByText(/当前范围没有启用的探头/)).not.toBeInTheDocument();fireEvent.change(screen.getByLabelText('搜索探头'),{target:{value:''}});expect(screen.getByText('1 只当前探头')).toBeVisible();expect(mutate).not.toHaveBeenCalled()
})
it('真实已编译payload的schema和revision不回传为可编辑配置，保留其它探头与CAS',async()=>{
 const original=read.getMockImplementation()!;read.mockImplementation(path=>path.split('?')[0].endsWith('/configuration')?Promise.resolve({...state,payload:JSON.stringify({schema:'HH-CONFIG-v1',revision:13,...config})}):original(path));renderInventory();fireEvent.click(await screen.findByRole('button',{name:'编辑采集配置'}));fireEvent.change(screen.getByLabelText('采样周期（秒）'),{target:{value:'40'}});fireEvent.click(screen.getByRole('button',{name:'检查变更'}));await screen.findByText('变更核对');fireEvent.click(screen.getByRole('button',{name:'保存并同步'}));await screen.findByText(/采集配置已保存/);const calls=mutate.mock.calls.filter(([path])=>String(path).includes('/configuration'));expect(calls).toHaveLength(2);for(const call of calls){expect(Object.keys(call[2].desired).sort()).toEqual(['buses','devices','node_id']);expect(call[2].expected_revision).toBe(13);expect(call[2].desired.devices.find((d:typeof device)=>d.asset_id==='retired')).toEqual(config.devices[1]);expect(call[2].desired.buses).toEqual(config.buses)}
})

vi.mock('./baseSampleTime', async () => ({ ...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'), useBaseBusinessTimezone: () => 'Asia/Shanghai' }))
