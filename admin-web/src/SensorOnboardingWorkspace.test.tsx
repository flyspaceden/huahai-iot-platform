import {PermissionContext} from './PermissionContext'
import {renderPond as render} from './test/pondScope'
import { webcrypto } from 'node:crypto'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import SensorOnboardingWorkspace, { onboardingReading } from './SensorOnboardingWorkspace'
import type { CollectionConfig, PhysicalSensor, Reading, Snapshot } from './SensorConfigurationWorkspace'
import type { Station, Gateway } from './types'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 's1', organizationId: 'org1', code: 'S1', name: '阳江测试基地', organization: '华海', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 0 }
const gateway: Gateway = { id: 'g1', stationCode: 'S1', code: 'G1', name: '测试盒子', serialNo: '', status: '正常', firmware: '1.1.1', lastSeen: '', source: 'DEVICE' }
const template = { template_id: 'air', version: 1, source_ref: 'manual', blocks: [{ block_id: 'read1', function: 3, start: 0, count: 2 }], outputs: ['temp', 'humidity'].map((key, index) => ({ channel_key: key, metric_code: 41101 + index, unit: index ? '%' : '℃', block_id: 'read1', register_offset: index, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false })) }
const model = { organization_id: 'org1', manufacturer: '厂家', model_name: '空气温湿度探头', template }
const config: CollectionConfig = { node_id: 'node1', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [] }
const snapshot: Snapshot = { desired_revision: 0, reported_revision: null, sync_status: 'NOT_CONFIGURED', payload: JSON.stringify(config), node_id: 'node1', binding_current: true }
const props = { station, gateways: [gateway], metrics: [], roles: ['PLATFORM_SUPER_ADMIN'], accountId: 'operator-1' }
async function fillContext(address = 4) {
  fireEvent.change(await screen.findByLabelText('安装测点'), { target: { value: 'p1' } })
  fireEvent.change(screen.getByLabelText('探头实际地址'), { target: { value: String(address) } })
}
function openModelTools() {
  const details = screen.getByText('找不到型号？添加型号资料').closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))
}
async function selectKnownProbe(address = 4) {
  await fillContext(address)
  await screen.findByRole('option', { name: '空气温湿度探头（版本 1）' })
  fireEvent.change(screen.getByLabelText('探头型号'), { target: { value: 'air:1' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：检查连接' }))
  return screen.findByRole('button', { name: '开始接入' })
}
const addition = (body: { desired: CollectionConfig }) => ({ added: [body.desired.devices.at(-1)!.asset_id], changed: [], removed: [] })
beforeEach(() => {
  sessionStorage.clear()
  vi.stubGlobal('crypto', webcrypto)
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path.includes('sensor-model-templates') ? { published: [model], drafts: [] } : path.split('?')[0].endsWith('/configuration') ? snapshot : path.includes('measurement-points') ? [{ point_id: 'p1', name: '一号棚' }] : path.split('?')[0].endsWith('runtime-status') ? { channels: [] } : []))
  mutate.mockReset()
})
afterEach(() => vi.unstubAllGlobals())

it('默认只显示当前接入任务，不将历史文件和重复草稿混在操作区', async () => {
  render(<SensorOnboardingWorkspace {...props} />)
  expect(await screen.findByRole('region', { name: '安装资料' })).toBeInTheDocument()
  expect(await screen.findByLabelText('探头实际地址')).toHaveValue(null)
  await screen.findByRole('option', { name: '空气温湿度探头（版本 1）' })
  expect(screen.queryByText('很长的旧说明书.pdf')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '上传并解析说明书' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '管理型号资料' })).toBeEnabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('上传和本地解析后立即打开本次草稿，展示指标及阻塞，不自动发布', async () => {
  const draft = { draft_id: 'draft1', revision: 1, status: 'DRAFT', template_id: 'air', organization_id: 'org1', manufacturer: '厂家', model_name: '新空气探头', source_ref: 'manual', candidate: template, unresolved_issues: ['温度符号待确认'], evidence: [], sample_frames: [] }
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/drafts/draft1') ? Promise.resolve(draft) : original(path))
  mutate.mockImplementation(async (path: string) => path === '/sensor-documents' ? { document_id: 'newdoc', original_filename: 'air.docx', media_type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', revision: 1, state: 'READY' } : { draft_id: 'draft1', revision: 1, processing_mode: 'LOCAL_TEXT', parse_summary: { source_kind: 'DOCX', table_count: 1, page_count: 1, unreadable_pages: [], truncated: false } })
  render(<SensorOnboardingWorkspace {...props} />)
  await fillContext()
  openModelTools()
  fireEvent.change(await screen.findByLabelText('选择说明书文件'), { target: { files: [new File(['test'], 'air.docx', { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' })] } })
  fireEvent.click(screen.getByRole('button', { name: '上传并解析说明书' }))
  expect(await screen.findByRole('region', { name: '当前识别结果' })).toHaveTextContent('新空气探头')
  expect(screen.getByRole('region', { name: '当前识别结果' })).toHaveTextContent('2 个测量指标')
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
  expect(screen.getByText(/仍有待解决问题/)).toBeInTheDocument()
  expect(mutate.mock.calls.map(call => call[0])).toEqual(['/sensor-documents', '/sensor-documents/newdoc/parse'])
})

it('保护PDF给出明确失败原因，不要求无效重复解析或声称已生成草稿', async () => {
  mutate.mockImplementation(async (path: string) => { if (path === '/sensor-documents') return { document_id: 'protected', original_filename: 'air.pdf', media_type: 'application/pdf', revision: 1, state: 'READY' }; throw { reasonCode: 'LOCAL_DOCUMENT_ENCRYPTED' } })
  render(<SensorOnboardingWorkspace {...props} />)
  await fillContext()
  openModelTools()
  fireEvent.change(await screen.findByLabelText('选择说明书文件'), { target: { files: [new File(['pdf'], 'air.pdf', { type: 'application/pdf' })] } })
  fireEvent.click(screen.getByRole('button', { name: '上传并解析说明书' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('未生成草稿')
  expect(screen.getByRole('alert')).toHaveTextContent('重复解析不会解除保护')
  expect(screen.queryByRole('region', { name: '当前识别结果' })).not.toBeInTheDocument()
})

it('已有型号跳过说明书，从保存目标到ACK和所有指标新入库分别展示', async () => {
  let current = snapshot
  let readings: Reading[] = []
  let runtimeChannels: Array<{ channel_id: string; status: string; error_code: string }> = []
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve(current) : path.includes('channel-telemetry') ? Promise.resolve(readings) : path.split('?')[0].endsWith('runtime-status') ? Promise.resolve({ channels: runtimeChannels }) : original(path))
  mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => {
    if (path.split('?')[0].endsWith('/preview')) return addition(body)
    current = { ...snapshot, desired_revision: 1, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(body.desired) }; return current
  })
  render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.click(await selectKnownProbe())
  expect(await screen.findByText('配置已保存，正在核对设备和数据')).toBeInTheDocument()
  expect(screen.queryByRole('link', { name: '查看基地大屏' })).not.toBeInTheDocument()
  await waitFor(() => expect(screen.getByText(/等待设备确认：目标 1/)).toBeInTheDocument())
  const device = JSON.parse(current.payload!).devices[0] as PhysicalSensor
  current = { ...current, reported_revision: 1, sync_status: 'APPLIED' }
  readings = device.channels.map((c, index) => ({ channel_id: c.channel_id, asset_id: device.asset_id, point_id: device.point_id, binding_revision: c.binding_revision, config_revision: 1, observed_at_ms: Date.now(), value: index ? 60 : 26, unit: index ? '%' : '℃', quality: 'SUSPECT', calibration_state: 'UNVERIFIED' }))
  fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  expect(await screen.findByRole('link', { name: '查看基地大屏' })).toHaveAttribute('href', '/screens/base/s1')
  expect(screen.getByText('已收到这只探头的新数据')).toBeInTheDocument()
  expect(screen.getAllByText(/质量：存疑/)).toHaveLength(2)
  expect(mutate.mock.calls.every(call => call[0].includes('/configuration'))).toBe(true)
  readings = readings.map(row => ({ ...row, calibration_state: 'VERIFIED' })); fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  await waitFor(() => expect(screen.getAllByText(/校准：已核验/)).toHaveLength(2))
  readings = readings.map(row => ({ ...row, quality: 'GOOD', calibration_state: 'AUTO_CHECKED' }))
  fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  await waitFor(() => expect(screen.getAllByText('自动检查通过')).toHaveLength(2))
  for (const unknown of ['FUTURE_CALIBRATION', 'constructor', '__proto__']) {
    readings = readings.map(row => ({ ...row, calibration_state: unknown }))
    await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新状态' })); await Promise.resolve() })
    await waitFor(() => expect(screen.getAllByText(/校准：待核对/)).toHaveLength(2))
    expect(screen.queryByText(unknown)).not.toBeInTheDocument()
  }
  readings = []; runtimeChannels = device.channels.map(channel => ({ channel_id: channel.channel_id, status: 'READ_ERROR', error_code: 'UNHANDLED_DEVICE_FAULT' })); fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  await waitFor(() => expect(screen.getAllByText('读取异常，请检查供电、接线和实际地址')).toHaveLength(2))
  expect(screen.queryByText('UNHANDLED_DEVICE_FAULT')).not.toBeInTheDocument(); expect(runtimeChannels[0].error_code).toBe('UNHANDLED_DEVICE_FAULT')
})

it('切换基地后忽略迟到的草稿，不展示或配置另一基地资料', async () => {
  let resolveDraft!: (value: unknown) => void
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/drafts/draft1') ? new Promise(resolve => { resolveDraft = resolve }) : path.includes('sensor-model-templates') ? Promise.resolve({ published: [model], drafts: [{ organization_id: 'org1', status: 'DRAFT', draft_id: 'draft1', model_name: '待打开草稿', unresolved_issues: [] }] }) : original(path))
  const { rerender } = render(<SensorOnboardingWorkspace {...props} />)
  await fillContext()
  openModelTools()
  fireEvent.click(await screen.findByRole('button', { name: '继续核对', hidden: true }))
  rerender(<SensorOnboardingWorkspace {...props} station={{ ...station, id: 's2', code: 'S2', organizationId: 'org2' }} />)
  await act(async () => resolveDraft({ organization_id: 'org1', status: 'DRAFT', model_name: '迟到的秘密资料', candidate: template }))
  expect(screen.queryByText('迟到的秘密资料')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '确认读数并继续接入' })).not.toBeInTheDocument()
})

it('权限不足没有上传、发布或修改设备的可执行入口', async () => {
  render(<SensorOnboardingWorkspace {...props} roles={['VIEWER']} />)
  await screen.findByLabelText('安装测点')
  expect(screen.queryByLabelText('选择说明书文件')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '下一步：检查连接' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('旧版本、旧绑定、旧探头、无效时刻和未ACK的读数均不能通过接入验收', () => {
  const device: PhysicalSensor = { asset_id: 'new', point_id: 'p1', bus_id: 'rs485-1', modbus_address: 4, interval_seconds: 30, enabled: true, template, channels: [{ channel_id: 'c1', channel_key: 'temp', enabled: true, binding_revision: 2 }] }
  const now = 200000
  const reading: Reading = { channel_id: 'c1', point_id: 'p1', asset_id: 'new', value: 26, unit: '℃', observed_at_ms: now, quality: 'SUSPECT', calibration_state: 'UNVERIFIED', config_revision: 10, binding_revision: 2 }
  const pack = { snapshot: { ...snapshot, desired_revision: 10, reported_revision: 10, sync_status: 'APPLIED' }, config, points: [], readings: [reading], runtime: { app_version: null, queue_pending: null, clock_valid: null, reported_at: null, channels: [] } }
  expect(onboardingReading(pack, device, device.channels[0], now)).toEqual(reading)
  const delayed = { ...reading, observed_at_ms: now - 150000 }
  expect(onboardingReading({ ...pack, readings: [delayed] }, device, device.channels[0], now)).toEqual(delayed)
  for (const patch of [{ binding_revision: 1 }, { asset_id: 'old' }, { point_id: 'old-point' }, { config_revision: 9 }, { observed_at_ms: 0 }, { observed_at_ms: now + 120000 }]) expect(onboardingReading({ ...pack, readings: [{ ...reading, ...patch }] }, device, device.channels[0], now)).toBeUndefined()
  expect(onboardingReading({ ...pack, snapshot: { ...pack.snapshot, reported_revision: 9 } }, device, device.channels[0], now)).toBeUndefined()
  expect(onboardingReading({ ...pack, snapshot: { ...pack.snapshot, binding_current: false } }, device, device.channels[0], now)).toBeUndefined()
})

it.each([true, false])('地址冲突提示仅匹配已启用配置，保留原探头（enabled=%s）', async existingEnabled => {
  const existing: PhysicalSensor = { asset_id: 'existing', point_id: 'p1', bus_id: 'rs485-1', modbus_address: 4, interval_seconds: 30, enabled: existingEnabled, template, channels: [{ channel_id: 'old-channel', channel_key: 'temp', binding_revision: 1, enabled: true }] }
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve({ ...snapshot, payload: JSON.stringify({ ...config, devices: [existing] }) }) : original(path))
  mutate.mockImplementation(async (_path: string, _method: string, body: { desired: CollectionConfig }) => addition(body))
  render(<SensorOnboardingWorkspace {...props} />)
  await fillContext(4)
  fireEvent.change(await screen.findByLabelText('探头型号'), { target: { value: 'air:1' } })
  const button = screen.getByRole('button', { name: '下一步：检查连接' })
  if (existingEnabled) {
    expect(button).toBeDisabled()
    expect(screen.getByRole('alert')).toHaveTextContent('地址 4 已用于一号棚')
    expect(mutate).not.toHaveBeenCalled()
  } else {
    fireEvent.click(button)
    fireEvent.click(await screen.findByRole('button', { name: '开始接入' }))
    await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
    expect(mutate.mock.calls[1][2].desired.devices[0]).toEqual(existing)
    expect(mutate.mock.calls[1][2].desired.devices).toHaveLength(2)
  }
})

it('遥测和运行查询失败不阻挡安装，也不宣称无数据或成功', async () => {
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => /channel-telemetry|runtime-status/.test(path) ? Promise.reject(new Error('timeout')) : original(path))
  render(<SensorOnboardingWorkspace {...props} />)
  mutate.mockImplementation(async (_path: string, _method: string, body: { desired: CollectionConfig }) => addition(body))
  const save = await selectKnownProbe(7)
  expect(save).toBeEnabled()
  fireEvent.click(save)
  expect(await screen.findByText('更新未完成，显示上次读取结果。')).toBeInTheDocument()
  expect(screen.queryByText('已收到这只探头的新数据')).not.toBeInTheDocument()
})

it.each([false, true])('新增同型号的地址11保留在用地址2，预览触及原探头就停止下发（%s）', async touchesExisting => {
  const old: PhysicalSensor = { asset_id: 'existing', point_id: 'p1', bus_id: 'rs485-1', modbus_address: 2, interval_seconds: 30, enabled: true, template,
    channels: template.outputs.map(o => ({ channel_id: 'existing-' + o.channel_key, channel_key: o.channel_key, binding_revision: 7, enabled: true })) }
  const previous = { ...config, devices: [old] }
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve({ ...snapshot, desired_revision: 12, payload: JSON.stringify(previous) }) : original(path))
  mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => path.endsWith('/preview')
    ? { ...addition(body), changed: touchesExisting ? [old.asset_id] : [] } : snapshot)
  render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.click(await selectKnownProbe(11))
  if (touchesExisting) expect(await screen.findByRole('alert')).toHaveTextContent('涉及已有探头')
  else await screen.findByText('配置已保存，正在核对设备和数据')
  expect(mutate).toHaveBeenCalledTimes(touchesExisting ? 1 : 2)
  for (const [, , request] of mutate.mock.calls) {
    const { desired, expected_revision } = request
    expect(expected_revision).toBe(12)
    expect(desired.buses).toEqual(previous.buses)
    expect(desired.devices[0]).toEqual(old)
    expect(desired.devices[1].modbus_address).toBe(11)
    expect(desired.devices[1].asset_id).not.toBe(old.asset_id)
    expect(desired.devices[1].channels.every((c: PhysicalSensor['channels'][number]) => !old.channels.some(prior => prior.channel_id === c.channel_id))).toBe(true)
  }
})

it('刷新后恢复安装信息，不重复填写；另一账号不会恢复本账号任务', async () => {
  const view = render(<SensorOnboardingWorkspace {...props} />)
  await selectKnownProbe(7)
  view.unmount()
  const next = render(<SensorOnboardingWorkspace {...props} />)
  expect(await screen.findByRole('button', { name: '开始接入' })).toBeEnabled()
  expect(screen.getByLabelText('本次安装信息')).toHaveTextContent('地址 7')
  expect(mutate).not.toHaveBeenCalled()
  next.rerender(<SensorOnboardingWorkspace {...props} accountId="another-user" />)
  expect(await screen.findByLabelText('探头实际地址')).toHaveValue(null)
  expect(screen.queryByLabelText('本次安装信息')).not.toBeInTheDocument()
})

it('保存回包丢失后刷新核对既有实体，不自动再写一份配置', async () => {
  let current = snapshot
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve(current) : original(path))
  mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => {
    if (path.split('?')[0].endsWith('/preview')) return addition(body)
    current = { ...snapshot, desired_revision: 1, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(body.desired) }
    throw new Error('reply lost')
  })
  const view = render(<SensorOnboardingWorkspace {...props} />)
  const save = await selectKnownProbe(7)
  fireEvent.click(save)
  expect(await screen.findByRole('alert')).toHaveTextContent('请核对本次保存结果')
  const target = JSON.parse(current.payload!)
  expect(target.devices[0].modbus_address).toBe(7)
  view.unmount()
  render(<SensorOnboardingWorkspace {...props} />)
  expect(await screen.findByText(/等待设备确认：目标 1/)).toBeInTheDocument()
  expect(mutate).toHaveBeenCalledTimes(2)
})

it('刷新后的显式重试保留完全相同的目标、实体、通道和幂等键', async () => {
  mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => { if (path.split('?')[0].endsWith('/preview')) return addition(body); throw new Error('unknown') })
  const view = render(<SensorOnboardingWorkspace {...props} />)
  const save = await selectKnownProbe(7)
  fireEvent.click(save); await screen.findByRole('alert')
  const first = mutate.mock.calls[1]
  view.unmount(); render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '核对本次保存' })); await screen.findByRole('alert')
  expect(mutate.mock.calls[2]).toEqual(first)
})

it('保存旧探头后可以接入下一只，旧检查点不覆盖新盒子和已确认总线', async () => {
  const nextGateway = { ...gateway, id: 'g2', name: '第二台盒子' }
  const secondBus = { ...config.buses[0], bus_id: 'rs485-2' }
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration')
    ? Promise.resolve({ ...snapshot, payload: JSON.stringify({ ...config, buses: [...config.buses, secondBus] }) })
    : original(path))
  let oldCheckpoint = ''
  mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => {
    if (path.split('?')[0].endsWith('/preview')) return addition(body)
    oldCheckpoint = sessionStorage.getItem(sessionStorage.key(0)!)!
    return { ...snapshot, desired_revision: 1, sync_status: 'WAITING_DEVICE', payload: JSON.stringify(body.desired) }
  })
  const view = render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.change(await screen.findByLabelText('接在哪一路'), { target: { value: 'rs485-1' } })
  fireEvent.click(await selectKnownProbe(7))
  expect(await screen.findByRole('button', { name: '加一只新探头' })).toBeEnabled()
  view.unmount()
  const previous = JSON.parse(oldCheckpoint)
  expect(previous.task.installation.preview).toBeTruthy()
  sessionStorage.setItem(sessionStorage.key(0)!, JSON.stringify({ ...previous, task: { ...previous.task, step: 3, assetId: previous.task.installation.assetId } }))
  const oldUrl = window.location.href
  window.history.replaceState(null, '', '/sensor-onboarding?gateway_id=g2&bus_id=rs485-2&address=11&template=air%3A1')
  try {
    render(<SensorOnboardingWorkspace {...props} gateways={[nextGateway]} />)
    expect(await screen.findByLabelText('接在哪一路')).toHaveValue('rs485-2')
    expect(screen.getByLabelText('连接的盒子')).toHaveValue('g2')
    expect(screen.getByLabelText('探头实际地址')).toHaveValue(11)
    expect(mutate).toHaveBeenCalledTimes(2)
  } finally { window.history.replaceState(null, '', oldUrl) }
})

it('改址承接使用设备确认的总线和实际地址，不沿用先前选中的另一条总线', async () => {
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration')
    ? Promise.resolve({ ...snapshot, payload: JSON.stringify({ ...config, buses: [...config.buses, { ...config.buses[0], bus_id: 'rs485-2' }] }) })
    : path.split('?')[0].endsWith('/address-changes')
      ? Promise.resolve({ request_id: 'address-job', status: 'APPLIED', bus_id: 'rs485-2', new_address: 11 })
      : original(path))
  render(<SensorOnboardingWorkspace {...props} />)
  fireEvent.change(await screen.findByLabelText('接在哪一路'), { target: { value: 'rs485-1' } })
  const details = screen.getByText('硬件地址工具').closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))
  fireEvent.click(await screen.findByRole('button', { name: '用新地址新增采样配置' }))
  expect(screen.getByLabelText('接在哪一路')).toHaveValue('rs485-2')
  expect(screen.getByLabelText('探头实际地址')).toHaveValue(11)
  expect(mutate).not.toHaveBeenCalled()
})

const featureAccess=(permissions:string[])=>({surface_mode:'BACKEND_AND_SCREEN' as const,effective_permissions:['surface.backend.access',...permissions],route_permissions:[{path:'/api/iot/admin/v1/sensor-model-templates/drafts',method:'POST',permission_code:'template.edit',surface:'BACKEND'},{path:'/api/iot/admin/v1/gateways/{gateway_id}/configuration',method:'POST',permission_code:'config.edit',surface:'BACKEND'}]})
it('仅采集配置权限可使用既有型号，不要求编辑公司型号资料', async () => {
  render(<PermissionContext.Provider value={featureAccess(['config.edit'])}><SensorOnboardingWorkspace {...props}/></PermissionContext.Provider>)
  expect(await selectKnownProbe()).toBeEnabled()
  expect(screen.queryByText('找不到型号？添加型号资料')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})
it('仅公司型号编辑权限不能借此修改任何塘内盒子的采集配置',async()=>{
 render(<PermissionContext.Provider value={featureAccess(['template.edit'])}><SensorOnboardingWorkspace {...props}/></PermissionContext.Provider>)
 expect(await screen.findByRole('button',{name:'下一步：检查连接'})).toBeDisabled()
 expect(screen.getByLabelText('连接的盒子')).toBeDisabled()
 expect(mutate).not.toHaveBeenCalled()
})

vi.mock('./baseSampleTime', async () => ({ ...await vi.importActual<typeof import('./baseSampleTime')>('./baseSampleTime'), useBaseBusinessTimezone: () => 'Asia/Shanghai' }))

it('新盒子还没有任何采集配置（目标版本 0）：“检查连接”给中性提示，点提示里的“开始接入”与页面底部按钮是同一次提交', async () => {
  mutate.mockImplementation(async (_path: string, _method: string, body: { desired: CollectionConfig }) => addition(body))
  render(<SensorOnboardingWorkspace {...props} />)
  await selectKnownProbe(4)
  fireEvent.click(screen.getByRole('button', { name: '检查连接' }))
  const notice = await screen.findByRole('status', { name: '还不能检查连接' })
  expect(notice).toHaveTextContent('这台盒子还没有任何采集配置，暂时不能单独检查连接')
  expect(screen.queryByText('盒子尚未应用当前采样配置。请先检查配置同步状态。')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(within(notice).getByRole('button', { name: '开始接入' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  expect(mutate.mock.calls[0][0].split('?')[0]).toBe('/gateways/g1/configuration/preview')
})

it('收到这只探头的新数据就算做完：清掉本次进度并告诉引导（再进来从“选择探头”开始，不会被当成没做完）', async () => {
  const { sensorTaskKey } = await import('./sensorOnboardingTask')
  const { testUnit } = await import('./test/pondScope')
  const device: PhysicalSensor = { asset_id: 'a1', point_id: 'p1', bus_id: 'rs485-1', modbus_address: 4, interval_seconds: 60, enabled: true, template, channels: [{ channel_id: 'c1', channel_key: 'temp', binding_revision: 1, enabled: true }] }
  const applied: Snapshot = { ...snapshot, desired_revision: 2, reported_revision: 2, sync_status: 'APPLIED', payload: JSON.stringify({ ...config, devices: [device] }) }
  const reading: Reading = { channel_id: 'c1', point_id: 'p1', asset_id: 'a1', value: 21.5, unit: '℃', observed_at_ms: Date.now() - 1000, quality: 'GOOD', calibration_state: 'AUTO_CHECKED', config_revision: 2, binding_revision: 1 }
  const original = read.getMockImplementation()!
  read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve(applied) : path.includes('channel-telemetry') ? Promise.resolve([reading]) : original(path))
  const key = sensorTaskKey('operator-1', 'org1', 's1', testUnit)
  sessionStorage.setItem(key, JSON.stringify({ at: Date.now(), task: { step: 3, gatewayId: 'g1', busId: 'rs485-1', address: 4, pointId: 'p1', newPoint: '', draftId: '', modelKey: 'air:1', assetId: 'a1', pointRequestKey: 'k' } }))
  const onProgress = vi.fn()
  render(<SensorOnboardingWorkspace {...props} onProgress={onProgress} />)
  expect(await screen.findByText('已收到这只探头的新数据')).toBeInTheDocument()
  await waitFor(() => expect(onProgress).toHaveBeenLastCalledWith({ step: 3, modelName: '空气温湿度探头', complete: true }))
  expect(sessionStorage.getItem(key)).toBeNull()
})

describe('485 有几路', () => {
  const boxes = [gateway, { ...gateway, id: 'g2', name: '第二台盒子' }]
  const withBuses = (bus_ids?: string[]) => {
    const original = read.getMockImplementation()!
    read.mockImplementation((path: string) => path.split('?')[0].endsWith('/configuration') ? Promise.resolve({ ...snapshot, payload: null, bus_ids }) : original(path))
    mutate.mockImplementation(async (path: string, _method: string, body: { desired: CollectionConfig }) => path.split('?')[0].endsWith('/preview') ? addition(body) : { ...snapshot, desired_revision: 1 })
  }
  const desired = () => (mutate.mock.calls[0][2] as { desired: CollectionConfig }).desired

  it('两路的盒子：让用户选接在哪一路，不预选，没选不能继续；换盒子、换型号后要重选', async () => {
    withBuses(['rs485-1', 'rs485-2'])
    read.mockImplementation((previous => (path: string) => path.includes('sensor-model-templates') ? Promise.resolve({ published: [model, { ...model, model_name: '另一种探头', template: { ...template, template_id: 'soil' } }], drafts: [] }) : previous(path))(read.getMockImplementation()!))
    render(<SensorOnboardingWorkspace {...props} gateways={boxes} />)
    fireEvent.change(await screen.findByLabelText('连接的盒子'), { target: { value: 'g1' } })
    await fillContext(1)
    await screen.findByRole('option', { name: '空气温湿度探头（版本 1）' })
    fireEvent.change(screen.getByLabelText('探头型号'), { target: { value: 'air:1' } })
    const port = () => screen.getByLabelText('接在哪一路') as HTMLSelectElement
    expect(port()).toHaveValue('')
    expect([...port().options].slice(1).map(o => o.textContent)).toEqual(['485 第 1 路（A1/B1）', '485 第 2 路（A2/B2）'])
    expect(screen.getByRole('button', { name: '下一步：检查连接' })).toBeDisabled()
    expect(screen.getByText('请选择接在哪一路')).toBeInTheDocument()
    fireEvent.change(port(), { target: { value: 'rs485-2' } })
    expect(screen.getByRole('button', { name: '下一步：检查连接' })).toBeEnabled()
    fireEvent.change(screen.getByLabelText('探头型号'), { target: { value: 'soil:1' } })
    expect(port()).toHaveValue('')
    fireEvent.change(port(), { target: { value: 'rs485-2' } })
    fireEvent.change(screen.getByLabelText('连接的盒子'), { target: { value: 'g2' } })
    expect(await screen.findByLabelText('接在哪一路')).toHaveValue('')
    await fillContext(1)
    fireEvent.change(port(), { target: { value: 'rs485-2' } })
    fireEvent.click(screen.getByRole('button', { name: '下一步：检查连接' }))
    fireEvent.click(await screen.findByRole('button', { name: '开始接入' }))
    await waitFor(() => expect(mutate).toHaveBeenCalled())
    expect(desired().buses.map(bus => bus.bus_id)).toEqual(['rs485-1', 'rs485-2'])
    expect(desired().devices[0]).toMatchObject({ bus_id: 'rs485-2', modbus_address: 1 })
  })

  it.each([[undefined, 'rs485-1'], [['rs485'], 'rs485']])('一路的盒子（%s）：不问接在哪一路，直接用它的那一路', async (bus_ids, expected) => {
    withBuses(bus_ids)
    render(<SensorOnboardingWorkspace {...props} />)
    fireEvent.click(await selectKnownProbe(1))
    expect(screen.queryByLabelText('接在哪一路')).not.toBeInTheDocument()
    expect(screen.getByLabelText('本次安装信息')).toHaveTextContent('485 · 地址 1')
    await waitFor(() => expect(mutate).toHaveBeenCalled())
    expect(desired().devices[0].bus_id).toBe(expected)
  })
})
