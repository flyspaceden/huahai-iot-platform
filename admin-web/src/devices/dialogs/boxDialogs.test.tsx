// 盒子页走后台接口的弹窗：升级、改通信参数、改探头地址。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import type { CollectionConfig } from '../../collectionConfig'
import { boxDetail, ids, probeDetail } from '../../test/devicesMock'
import { BusParamsDialog } from './BusParams'
import { ChangeAddressDialog } from './ChangeAddress'
import { UpgradeDialog } from './Upgrade'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: api }))

const onClose = vi.fn(), onDone = vi.fn()
const props = { client: {} as FarmClient, org: ids.org, detail: boxDetail(), onClose, onDone }
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const paths = () => api.mutate.mock.calls.map(call => String(call[0]).split('?')[0])
const answer = (replies: Record<string, unknown>) => api.read.mockImplementation(async (path: string) => {
  const key = Object.keys(replies).find(item => path.split('?')[0].endsWith(item))
  if (!key) throw new Error('unexpected ' + path)
  return replies[key]
})
beforeEach(() => { api.read.mockReset(); api.mutate.mockReset().mockResolvedValue({ ok: true }); onClose.mockReset(); onDone.mockReset() })

const device = (asset_id: string, modbus_address: number) => ({
  asset_id, point_id: 'p', bus_id: 'rs485-1', modbus_address, interval_seconds: 60, enabled: true,
  template: { template_id: 'test-water-a', version: 1, source_ref: '', blocks: [{ block_id: 'b', function: 3, start: 0, count: 1 }], outputs: [] }, channels: [{ channel_id: 'c', channel_key: 'k', binding_revision: 1, enabled: true }],
})
const configuration: CollectionConfig = { node_id: 'n', buses: [{ bus_id: 'rs485-1', baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 }], devices: [device('probe-water-1', 1), device('probe-2', 2)] }
const snapshot = { desired_revision: 4, reported_revision: 4, sync_status: 'APPLIED', payload: JSON.stringify({ schema: 1, revision: 4, ...configuration }), node_id: 'n', binding_current: true }

describe('升级程序', () => {
  const state = { deployment_version: 2, deployment_id: 'd1', status: 'HEALTHY', active_version: '2.1.0', previous_version: '2.0.0', desired_version: null, capability_ready: true, hardware: 'ED1-V2' }
  const releases = ['2.9.0', '2.10.0'].map(version => ({ version, target_hardware: 'ED1-V2' })).concat({ version: '3.0.0', target_hardware: 'ED2-V1' })

  it.each([['ROLLED_BACK', '已回退'], ['RECOVERY_REQUIRED', '需要现场恢复']])('%s 照原样显示；能升到这种盒子最新的版本，也能退回上一版', async (status, text) => {
    answer({ '/application-state': { ...state, status }, '/gateway-app-releases': releases })
    const view = render(<UpgradeDialog {...props} />)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByText('2.1.0 → 2.10.0')).toBeInTheDocument()
    click('开始升级')
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(api.mutate.mock.calls[0][2]).toEqual({ gateway_id: ids.box, release_version: '2.10.0', expected_version: 2 })
    view.unmount()
    render(<UpgradeDialog {...props} />)
    fireEvent.click(await screen.findByRole('button', { name: '退回上一版' }))
    expect(screen.getByText('2.1.0 → 2.0.0')).toBeInTheDocument()
    click('退回')
    await waitFor(() => expect(paths()[1]).toBe('/gateway-app-deployments/d1/rollback'))
  })

  it('正在升级时不能再点', async () => {
    answer({ '/application-state': { ...state, status: 'DOWNLOADING', desired_version: '2.10.0' }, '/gateway-app-releases': releases })
    render(<UpgradeDialog {...props} />)
    expect(await screen.findByText(/正在下载/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /开始升级|退回/ })).not.toBeInTheDocument()
  })
})

it('改通信参数：先检查再存，这一路的探头位置版本加一', async () => {
  answer({ '/configuration': snapshot })
  render(<BusParamsDialog {...props} />)
  fireEvent.change(await screen.findByLabelText('波特率'), { target: { value: '4800' } })
  click('保存')
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(paths()).toEqual([`/gateways/${ids.box}/configuration/preview`, `/gateways/${ids.box}/configuration`])
  const body = api.mutate.mock.calls[1][2] as { desired: CollectionConfig; expected_revision: number }
  expect(body.expected_revision).toBe(4)
  expect(body.desired.buses[0].baudrate).toBe(4800)
  expect(body.desired.devices[0].channels[0].binding_revision).toBe(2)
})

describe('改探头地址', () => {
  const models = (address_profile: string | null) => ({ published: [{ organization_id: ids.org, model_name: 'A', template: { template_id: 'test-water-a', version: 1 }, address_profile }] })
  const open = (profile: string | null, task: unknown = null) => {
    answer({ '/configuration': snapshot, '/address-changes': task, '/sensor-model-templates': models(profile) })
    render(<ChangeAddressDialog {...props} probe={probeDetail()} />)
  }
  const task = { request_id: 'r', profile_id: 'LD758C_ID_0064_V1', bus_id: 'rs485-1', old_address: 1, new_address: 5 }

  it('型号不支持：直接说不能在这里改', async () => {
    open(null)
    expect(await screen.findByText('这种探头不能在这里改地址。')).toBeInTheDocument()
  })

  it('按型号锁定，只挑新地址；没确认只接着一只探头前不能写', async () => {
    open('LD758C_ID_0064_V1')
    expect(await screen.findByLabelText('改成')).toHaveValue('3')
    click('下一步')
    expect(screen.getByLabelText('改地址规则（支持的型号）')).toBeDisabled()
    expect(screen.getByLabelText('改前硬件地址')).toHaveValue(1)
    expect(screen.getByLabelText('改后硬件地址')).toHaveValue(3)
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeEnabled())
    expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox'))
    await waitFor(() => expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeEnabled())
  })

  it('上次结果不确定：打开就是核对，不能再写', async () => {
    open('LD758C_ID_0064_V1', { ...task, status: 'UNCERTAIN', reconciled_address: null })
    expect(await screen.findByRole('button', { name: '只读核对旧地址 1' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: '执行一次硬件改地址并核验' })).toBeDisabled()
  })

  it('探头写好了、盒子的设置还没存：接着存新地址', async () => {
    open('LD758C_ID_0064_V1', { ...task, status: 'APPLIED' })
    fireEvent.click(await screen.findByRole('button', { name: '用新地址 5 继续' }))
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 5'))
    const body = api.mutate.mock.calls[1][2] as { desired: CollectionConfig }
    expect(body.desired.devices.map(item => item.modbus_address)).toEqual([5, 2])
  })
})
