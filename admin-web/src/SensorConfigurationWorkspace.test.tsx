import {renderPond as render} from './test/pondScope'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { emptyConfiguration } from './busName'
import SensorConfigurationWorkspace, { CollectionEditor } from './SensorConfigurationWorkspace'
import { type SensorTemplate, usableConfiguration } from './collectionConfig'
import type { Gateway, Station } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 'station-1', organizationId: 'org-1', code: 'S1', name: '阳江设备联调点', organization: '华海', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 0 }
const gateway: Gateway = { id: 'gateway-1', stationId: station.id, nodeId: 'node-1', code: 'G1', name: '阳江盒子', stationCode: 'S1', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'DEVICE' }
const template: SensorTemplate = { template_id: 'soil', version: 1, source_ref: 'manual', blocks: [{ block_id: 'both', function: 3, start: 0, count: 2 }], outputs: ['temperature', 'moisture'].map((name, i) => ({ channel_key: name, metric_code: 41301 + i, unit: i ? '%VWC' : '℃', block_id: 'both', register_offset: i, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false })) }
const state = { desired_revision: 0, reported_revision: null, sync_status: 'NOT_CONFIGURED', payload: null, node_id: 'node-1', binding_current: true }
const points = [{ point_id: 'point-1', name: '一号棚' }]
beforeEach(() => {
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.includes('configuration') ? state : path.includes('sensor-model') ? { published: [{ organization_id: 'org-1', model_name: '土壤温湿度探头', template }] } : path.includes('measurement-points') ? points : []))
  mutate.mockReset().mockResolvedValue({ added: ['asset-1'], changed: [], removed: [] })
})
function openEditor(onSaved = vi.fn()) {
  render(<CollectionEditor edit={{ configuration: { node_id: 'node-1', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }, revision: 0 }} gatewayId={gateway.id!} stationId={station.id!} models={[{ organization_id: 'org-1', model_name: '土壤温湿度探头', template }]} points={points} metrics={[]} preferredTemplateKey="" onClose={() => {}} onSaved={onSaved} />)
  return onSaved
}
async function fill() {
  fireEvent.change(screen.getByLabelText('已发布型号'), { target: { value: 'soil:1' } })
  fireEvent.change(screen.getByLabelText('安装测点'), { target: { value: 'point-1' } })
  fireEvent.click(screen.getByRole('button', { name: '检查变更' }))
  await screen.findByText('变更核对')
}
it('采集列表优先显示，硬件改地址默认收起且展开也不会自动写入', async () => {
  const original = read.getMockImplementation()!
  read.mockImplementation(path => path.split('?')[0].endsWith('/address-changes') ? Promise.resolve(null) : original(path))
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  const heading = await screen.findByRole('heading', { name: '已配置传感器与测点' })
  const details = screen.getByText('修改探头硬件地址').closest('details') as HTMLDetailsElement
  expect(details.open).toBe(false)
  expect(heading.compareDocumentPosition(details) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(screen.queryByLabelText('改地址规则（支持的型号）')).not.toBeInTheDocument()
  expect(read.mock.calls.some(call => call[0].endsWith('/address-changes'))).toBe(false)
  details.open = true; fireEvent(details, new Event('toggle'))
  await screen.findByLabelText('改地址规则（支持的型号）')
  expect(screen.getByText(/不是扫描或自动识别出的传感器列表/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: '' } })
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  await screen.findByRole('heading', { name: '已配置传感器与测点' })
  expect(screen.queryByLabelText('改地址规则（支持的型号）')).not.toBeInTheDocument()
})
it('按实体创建多个通道，不要求用户写JSON，保存不假称设备已生效', async () => {
  const saved = openEditor(); await fill()
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  const save = mutate.mock.calls.find(call => call[0] === '/gateways/gateway-1/configuration')!
  expect(save[2].desired.devices).toHaveLength(1)
  expect(save[2].desired.devices[0].channels).toHaveLength(2)
  expect(save[2].expected_revision).toBe(0)
  expect(saved).toHaveBeenCalledWith(save[2].desired.devices[0].asset_id)
})
it('配置页把新增导向独立接入页并带入盒子和刚发布的型号', async () => {
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']} preferredTemplateKey="soil:1" />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  const link = await screen.findByRole('link', { name: '接入刚发布的型号' })
  const url = new URL((link as HTMLAnchorElement).href)
  expect(url.pathname).toBe('/sensor-onboarding')
  expect(url.searchParams.get('gateway_id')).toBe(gateway.id)
  expect(url.searchParams.get('template')).toBe('soil:1')
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('查看者不能新增或编辑配置', async () => {
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['VIEWER']} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  await screen.findByText('后台目标版本')
  expect(screen.queryByRole('link', { name: '新增传感器' })).not.toBeInTheDocument()
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
it('保存结果未知时重试同一个幂等键，字段改动使预览失效', async () => {
  await openEditor(); await fill()
  mutate.mockRejectedValueOnce(new Error('network'))
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  await screen.findByRole('alert')
  const first = mutate.mock.calls.at(-1)![3]
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  await waitFor(() => expect(mutate.mock.calls.at(-1)![3]).toEqual(first))
})
it('改变采样周期后必须重新检查变更', async () => {
  await openEditor(); await fill()
  fireEvent.change(screen.getByLabelText('采样周期（秒）'), { target: { value: '60' } })
  expect(screen.getByRole('button', { name: '保存并同步' })).toBeDisabled()
})
it.each([
  ['CONFIG_METRIC_STATION_MISMATCH', '已启用指标不适用于当前基地类别'],
  ['CONFIG_METRIC_UNAVAILABLE', '已启用指标尚未获准入库'],
  ['CONFIG_METRIC_UNIT_MISMATCH', '模板单位与登记指标不一致'],
])('发布前 %s 给出可操作原因且不声称已保存', async (reasonCode, message) => {
  await openEditor(); await fill()
  mutate.mockRejectedValueOnce({ reasonCode })
  fireEvent.click(screen.getByRole('button', { name: '保存并同步' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(message)
  expect(screen.getByRole('alert')).not.toHaveTextContent('结果不确定时')
  expect(screen.queryByText(/目标配置已保存/)).not.toBeInTheDocument()
})
it('预览不偷偷创建测点，必须明确点击独立建档动作', async () => {
  await openEditor()
  fireEvent.change(screen.getByLabelText('已发布型号'), { target: { value: 'soil:1' } })
  fireEvent.change(screen.getByLabelText('安装测点'), { target: { value: 'new' } })
  fireEvent.change(screen.getByLabelText('新测点名称'), { target: { value: '新棚' } })
  expect(screen.getByRole('button', { name: '检查变更' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
  mutate.mockResolvedValueOnce({ point_id: 'point-new', name: '新棚' })
  fireEvent.click(screen.getByRole('button', { name: '创建测点档案' }))
  await screen.findByRole('option', { name: '新棚' })
  expect(mutate.mock.calls[0][0]).toBe('/measurement-points')
  expect(screen.getByRole('button', { name: '检查变更' })).toBeEnabled()
})
it('异常配置形状不能成为可编辑的空配置', () => {
  expect(usableConfiguration({})).toBe(false)
  expect(usableConfiguration({ node_id: 'n', buses: [], devices: [] })).toBe(false)
  expect(usableConfiguration({ node_id: 'n', buses: [{ bus_id: 'bus', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [{}] })).toBe(false)
})
it('服务不可用不会显示已保存或假空配置', async () => {
  read.mockRejectedValue({ reasonCode: 'ADMIN_CAPABILITY_DISABLED' })
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '新增传感器' })).not.toBeInTheDocument()
})
it('切换基地后丢弃旧请求返回', async () => {
  let resolve!: (value: unknown) => void
  read.mockImplementationOnce(() => new Promise(r => { resolve = r }))
  const { rerender } = render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={[]} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  rerender(<SensorConfigurationWorkspace station={{ ...station, id: 'station-2', code: 'S2' }} gateways={[]} roles={[]} />)
  await act(async () => resolve(state))
  expect(screen.queryByText('后台目标版本')).not.toBeInTheDocument()
})
it('测点修改后把旧读数标成旧绑定采样，不冒充新测点数据', async () => {
  const config = { node_id: 'node-1', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [{ asset_id: 'p1', point_id: 'point-2', bus_id: 'rs485-1', modbus_address: 1, interval_seconds: 30, enabled: true, template, channels: [{ channel_id: 'c1', channel_key: 'temperature', binding_revision: 2, enabled: true }] }] }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('/configuration') ? { ...state, desired_revision: 2, reported_revision: 1, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(config) }
    : path.includes('sensor-model') ? { published: [{ organization_id: 'org-1', model_name: '探头', template }] }
    : path.includes('measurement-points') ? [...points, { point_id: 'point-2', name: '二号棚' }]
    : path.includes('channel-telemetry') ? [{ channel_id: 'c1', point_id: 'point-1', asset_id: 'p1', value: 28.2, unit: '℃', observed_at_ms: Date.now(), binding_revision: 1, config_revision: 1 }]
    : { channels: [] }))
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={[]} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  expect(await screen.findByText(/旧绑定采样（一号棚）/)).toHaveTextContent('不是当前目标绑定的新读数')
  expect(screen.getByText('二号棚')).toBeInTheDocument()
})

it.each(['FUTURE_QUALITY', 'constructor', '__proto__'])('已核验读数也使用中文质量状态，未知质量%s不冒充正常或改变原记录', async unknownQuality => {
  const config = { node_id: 'node-1', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [{ asset_id: 'a1', point_id: 'point-1', bus_id: 'rs485-1', modbus_address: 1, interval_seconds: 30, enabled: true, template, channels: [{ channel_id: 'c1', channel_key: 'temperature', binding_revision: 1, enabled: true }, { channel_id: 'c2', channel_key: 'moisture', binding_revision: 1, enabled: true }] }] }
  const readings = ['GOOD', unknownQuality].map((quality, i) => ({ channel_id: 'c' + (i + 1), point_id: 'point-1', asset_id: 'a1', value: 28.2, unit: '℃', observed_at_ms: Date.now(), binding_revision: 1, config_revision: 1, calibration_state: 'VERIFIED', quality }))
  const original = read.getMockImplementation()!
  read.mockImplementation(path => Promise.resolve(path.includes('/configuration') ? { ...state, desired_revision: 1, reported_revision: 1, sync_status: 'APPLIED', payload: JSON.stringify(config) } : path.includes('channel-telemetry') ? readings : path.endsWith('runtime-status') ? { channels: [] } : undefined).then(value => value ?? original(path)))
  render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={[]} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: gateway.id } })
  expect(await screen.findByText(/质量标记良好/)).toBeVisible(); expect(screen.getByText(/质量待核验/)).toBeVisible()
  expect(screen.queryByText(unknownQuality)).not.toBeInTheDocument(); expect(readings.map(r => r.quality)).toEqual(['GOOD', unknownQuality]); expect(mutate).not.toHaveBeenCalled()
})
it('总线维护从已编译payload编辑时只发送规格字段，版本仅放在CAS参数',async()=>{
 const compiled={schema:'HH-CONFIG-v1',revision:13,node_id:'node-1',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[]};const original=read.getMockImplementation()!;read.mockImplementation(path=>path.split('?')[0].endsWith('/configuration')?Promise.resolve({...state,desired_revision:13,reported_revision:13,sync_status:'APPLIED',payload:JSON.stringify(compiled)}):original(path));render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']}/>);fireEvent.change(screen.getByLabelText('采集盒子'),{target:{value:gateway.id}});fireEvent.click(await screen.findByRole('button',{name:'设置总线通信参数'}));fireEvent.change(screen.getByLabelText('波特率'),{target:{value:'19200'}});fireEvent.click(screen.getByLabelText('已核对这条总线上所有探头的实际参数。'));fireEvent.click(screen.getByRole('button',{name:'保存总线配置'}));await screen.findByText(/总线目标参数已保存/);const calls=mutate.mock.calls.filter(([path])=>String(path).includes('/configuration'));expect(calls).toHaveLength(2);for(const call of calls){expect(Object.keys(call[2].desired).sort()).toEqual(['buses','devices','node_id']);expect(call[2].expected_revision).toBe(13);expect(call[2].desired.buses[0].baudrate).toBe(19200)}
})

vi.mock('./baseSampleTime', async () => ({ ...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'), useBaseBusinessTimezone: () => 'Asia/Shanghai' }))

it('长总线编号只缩略标签，真实DOM选择与预览保存均使用原bus_id',async()=>{
 const longBus='rs485-field-20261114-000002',config={node_id:'node-1',buses:[{bus_id:'rs485-1',baudrate:9600,data_bits:8,parity:'N',stop_bits:1},{bus_id:longBus,baudrate:9600,data_bits:8,parity:'N',stop_bits:1}],devices:[]};const original=read.getMockImplementation()!;read.mockImplementation(path=>path.split('?')[0].endsWith('/configuration')?Promise.resolve({...state,desired_revision:13,reported_revision:13,sync_status:'APPLIED',payload:JSON.stringify(config)}):original(path));render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']}/>);fireEvent.change(screen.getByLabelText('采集盒子'),{target:{value:gateway.id}});fireEvent.click(await screen.findByRole('button',{name:'设置总线通信参数'}));const select=screen.getByLabelText('选择总线') as HTMLSelectElement,option=Array.from(select.options).find(o=>o.textContent?.includes('…'))!;expect(option).toBeDefined();expect(option.value).toBe(longBus);fireEvent.change(select,{target:{value:option.value}});expect(select.value).toBe(longBus);fireEvent.change(screen.getByLabelText('波特率'),{target:{value:'19200'}});fireEvent.click(screen.getByLabelText('已核对这条总线上所有探头的实际参数。'));fireEvent.click(screen.getByRole('button',{name:'保存总线配置'}));await screen.findByText(/总线目标参数已保存/);const calls=mutate.mock.calls.filter(([path])=>String(path).includes('/configuration'));expect(calls).toHaveLength(2);for(const call of calls){expect(call[2].desired.buses).toEqual([{...config.buses[0]},{...config.buses[1],baudrate:19200}]);expect(call[2].expected_revision).toBe(13)}
})

it('两路的盒子：设参数和新增探头都不预选哪一路，没选不能保存',async()=>{
 const original=read.getMockImplementation()!;read.mockImplementation(path=>path.split('?')[0].endsWith('/configuration')?Promise.resolve({...state,bus_ids:['rs485-1','rs485-2']}):original(path))
 const view=render(<SensorConfigurationWorkspace station={station} gateways={[gateway]} roles={['PLATFORM_SUPER_ADMIN']}/>);fireEvent.change(screen.getByLabelText('采集盒子'),{target:{value:gateway.id}});fireEvent.click(await screen.findByRole('button',{name:'设置总线通信参数'}))
 expect(screen.getByLabelText('选择总线')).toHaveValue('');expect(screen.queryByLabelText('波特率')).not.toBeInTheDocument();expect(screen.getByRole('button',{name:'保存总线配置'})).toBeDisabled()
 fireEvent.change(screen.getByLabelText('选择总线'),{target:{value:'rs485-2'}});expect(screen.getByLabelText('波特率')).toHaveValue('9600')
 view.unmount()
 render(<CollectionEditor edit={{configuration:emptyConfiguration('node-1',['rs485-1','rs485-2']),revision:0}} gatewayId={gateway.id!} stationId={station.id!} models={[{organization_id:'org-1',model_name:'土壤温湿度探头',template}]} points={points} metrics={[]} preferredTemplateKey="" onClose={()=>{}} onSaved={()=>{}}/>)
 fireEvent.change(screen.getByLabelText('已发布型号'),{target:{value:'soil:1'}});fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'point-1'}})
 expect(screen.getByLabelText('接在哪一路')).toHaveValue('');expect(screen.getByText('请选择接在哪一路。')).toBeInTheDocument();expect(screen.getByRole('button',{name:'检查变更'})).toBeDisabled()
 fireEvent.change(screen.getByLabelText('接在哪一路'),{target:{value:'rs485-2'}});expect(screen.getByRole('button',{name:'检查变更'})).toBeEnabled()
})
