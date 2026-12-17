// 盒子页走后台接口的弹窗：升级、改通信参数、改探头地址。
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import type { CollectionConfig } from '../../collectionConfig'
import { boxDetail, ids, probeDetail } from '../../test/devicesMock'
import { BusParamsDialog } from './BusParams'
import type { AddressProfile } from '../devices.api'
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
  const releases = ['2.9.0', '2.10.0', '2.11.0'].map(version => ({ version, target_hardware: 'ED1-V2' })).concat({ version: '3.0.0', target_hardware: 'ED2-V1' })
  // 2.11.0 只登记来试用，后端没标成最新
  const bundles = [{ version: '2.10.0', hardware: 'ED1-V2', latest: true }, { version: '2.11.0', hardware: 'ED1-V2', latest: false }, { version: '3.0.0', hardware: 'ED2-V1', latest: true }]

  it.each([['ROLLED_BACK', '升级没成功，已自动退回'], ['RECOVERY_REQUIRED', '要到现场恢复']])('%s 和盒子页说法一样；升到后端标的最新版本，也能退回上一版', async (status, text) => {
    answer({ '/application-state': { ...state, status }, '/gateway-app-releases': releases, '/gateway-install-bundles': bundles })
    const view = render(<UpgradeDialog {...props} />)
    expect(await screen.findByText(text)).toBeInTheDocument()
    expect(screen.getByText('2.1.0 → 2.10.0')).toBeInTheDocument()
    click('开始升级')
    await waitFor(() => expect(onDone).toHaveBeenCalled())
    expect(api.mutate.mock.calls[0][2]).toEqual({ gateway_id: ids.box, release_version: '2.10.0', expected_version: 2 })
    view.unmount()
    render(<UpgradeDialog {...props} />)
    fireEvent.click(await screen.findByRole('button', { name: '退回到 2.0.0' }))
    expect(screen.getByText('2.1.0 → 2.0.0')).toBeInTheDocument()
    click('退回到 2.0.0')
    await waitFor(() => expect(paths()[1]).toBe('/gateway-app-deployments/d1/rollback'))
  })

  it('正在升级时不能再点', async () => {
    answer({ '/application-state': { ...state, status: 'DOWNLOADING', desired_version: '2.10.0' }, '/gateway-app-releases': releases, '/gateway-install-bundles': bundles })
    render(<UpgradeDialog {...props} />)
    expect(await screen.findByText('正在升级（2.10.0）')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /开始升级|退回/ })).not.toBeInTheDocument()
  })

  it('退回过以后，上一版比现在的新：写“升到”', async () => {
    answer({ '/application-state': { ...state, active_version: '2.0.0', previous_version: '2.1.0' }, '/gateway-app-releases': releases, '/gateway-install-bundles': bundles })
    render(<UpgradeDialog {...props} />)
    expect(await screen.findByRole('button', { name: '升到 2.1.0' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /退回/ })).not.toBeInTheDocument()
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

it.each([['PUBLISHED_TEMPLATE_UNTRUSTED', 422, '点“再发一次”'], ['SAMPLING_INTERVAL_BELOW_PROFILE', 422, '读得太勤'], ['TEMPLATE_PLATFORM_CONFLICT', 409, '联系平台']])('改通信参数存不上时说清下一步：%s', async (reasonCode, status, text) => {
  answer({ '/configuration': snapshot })
  api.mutate.mockRejectedValue(Object.assign(new Error('x'), { reasonCode, status }))
  render(<BusParamsDialog {...props} />)
  fireEvent.change(await screen.findByLabelText('波特率'), { target: { value: '4800' } })
  click('保存')
  expect(await screen.findByRole('alert')).toHaveTextContent(text)
})

describe('改探头地址', () => {
  const open = (address_profile: AddressProfile | null, task: unknown = null, devices = configuration.devices) => {
    answer({ '/configuration': { ...snapshot, payload: JSON.stringify({ schema: 1, revision: 4, ...configuration, devices }) }, '/address-changes': task })
    render(<ChangeAddressDialog {...props} probe={probeDetail({ address_profile })} />)
  }
  const task = { request_id: 'r', profile_id: 'LD758C_ID_0064_V1', bus_id: 'rs485-1', old_address: 1, new_address: 5, config_revision: 4 }

  it('型号不支持：直接说不能在这里改', async () => {
    open(null)
    expect(await screen.findByText('这种探头不能在这里改地址。')).toBeInTheDocument()
  })

  it('按型号锁定，只挑新地址；没确认只接着一只探头前不能写', async () => {
    open('LD758C_ID_0064_V1')
    expect(await screen.findByLabelText('改成')).toHaveValue('3')
    click('下一步')
    expect(screen.queryByLabelText('改地址规则（支持的型号）')).not.toBeInTheDocument()
    expect(screen.getByLabelText('原来的地址')).toHaveValue(1)
    expect(screen.getByLabelText('新地址')).toHaveValue(3)
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeEnabled())
    expect(screen.getByRole('button', { name: '改地址' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox'))
    await waitFor(() => expect(screen.getByRole('button', { name: '改地址' })).toBeEnabled())
  })

  it('型号已经收起、公司选不到了：在用的探头仍能改，上次没存完的也能接着存', async () => {
    const hidden = (path: string) => path.startsWith('/sensor-model-templates') ? { published: [], drafts: [] } : undefined
    const start = (saved: unknown) => {
      open('LD758C_ID_0064_V1', saved)
      const before = api.read.getMockImplementation()!
      api.read.mockImplementation(async (path: string) => hidden(path) ?? before(path))
    }
    start(null)
    expect(await screen.findByLabelText('改成')).toHaveValue('3')
    cleanup()
    start({ ...task, status: 'APPLIED' })
    expect(await screen.findByText(/盒子设置还没存/)).toBeInTheDocument()
    api.mutate.mockResolvedValue({ revision: 5 })
    click('再存一次')
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 5，要重新校准'))
  })

  it('上次结果不确定：打开就是核对，不能再写', async () => {
    open('LD758C_ID_0064_V1', { ...task, status: 'UNCERTAIN', reconciled_address: null })
    expect(await screen.findByRole('button', { name: '只读核对旧地址 1' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('checkbox'))
    expect(screen.getByRole('button', { name: '改地址' })).toBeDisabled()
  })

  it('别的探头的改址记录不当成这只的：新地址有别的探头在用', async () => {
    open('LD758C_ID_0064_V1', { ...task, new_address: 2, status: 'APPLIED' })
    expect(await screen.findByLabelText('改成')).toHaveValue('3')
  })

  it('别的探头的改址记录不当成这只的：那只已经取下，盒子设置比记录新', async () => {
    open('LD758C_ID_0064_V1', { ...task, new_address: 2, status: 'APPLIED', config_revision: 3 }, [device('probe-water-1', 1)])
    expect(await screen.findByText(/是这只吗/)).toBeInTheDocument()
    click('不是')
    expect(await screen.findByLabelText('改成')).toHaveValue('2')
    // 挑了同一个新地址，也要真的写一次
    click('下一步')
    await waitFor(() => expect(screen.getByRole('checkbox')).toBeEnabled())
    expect(screen.queryByText(/写入及读回均已验证/)).not.toBeInTheDocument()
    expect(api.mutate).not.toHaveBeenCalled()
  })

  it('上次探头写好了、设置还没存：接着存；不是这只的可以重新选', async () => {
    open('LD758C_ID_0064_V1', { ...task, status: 'APPLIED' })
    expect(await screen.findByText(/盒子设置还没存/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重新选地址' })).toBeInTheDocument()
    api.mutate.mockResolvedValue({ revision: 5 })
    click('再存一次')
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 5，要重新校准'))
    expect(paths()).toEqual([`/gateways/${ids.box}/address-changes/r/apply`])
    expect(api.mutate.mock.calls[0][2]).toEqual({ physical_asset_id: ids.probe, confirmed: false })
  })

  it.each([['OK', true], ['FAILED', false]])('写完以后别人又存过设置：认了是这只，新地址试读 %s', async (status, reads) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      open('LD758C_ID_0064_V1', { ...task, status: 'APPLIED', config_revision: 3 })
      const before = api.read.getMockImplementation()!
      api.read.mockImplementation(async (path: string) => path.includes('/diagnostic-reads/') ? { request_id: 'trial', status } : before(path))
      api.mutate.mockImplementation(async (path: string) => path.includes('/apply') ? { revision: 5 } : { request_id: 'trial', status: 'PENDING' })
      expect(await screen.findByText('上次把地址从 1 改成 5 已经写进探头，但没存上。是这只吗？')).toBeInTheDocument()
      click('是这只')
      await vi.advanceTimersByTimeAsync(2100)
      expect(api.mutate.mock.calls[0][2]).toMatchObject({ bus_id: 'rs485-1', address: 5 })
      if (reads) {
        await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 5，要重新校准'))
        expect(api.mutate.mock.calls[1][2]).toEqual({ physical_asset_id: ids.probe, confirmed: true })
      } else {
        expect(await screen.findByRole('alert')).toHaveTextContent('地址 5 读不到，不是这只或没接好')
        expect(paths()).toHaveLength(1)
        expect(screen.getByRole('button', { name: '不是' })).toBeInTheDocument()
      }
    } finally { vi.useRealTimers() }
  })

  it.each(['ADDRESS_CHANGE_NOT_VERIFIED', 'ADDRESS_DEVICE_CHANGED', 'ADDRESS_CHANGE_SUPERSEDED', 'ADDRESS_CONFIRM_REQUIRED'])('再存也没用的（%s）：叫人关掉重新改', async reasonCode => {
    open('LD758C_ID_0064_V1', { ...task, status: 'APPLIED' })
    api.mutate.mockRejectedValue(Object.assign(new Error('x'), { reasonCode, status: 409 }))
    fireEvent.click(await screen.findByRole('button', { name: '再存一次' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('请关掉后重新点“改地址”')
  })

  it('写到一半关掉再打开：刷新读到写成了，自动存设置', async () => {
    const state = { ...task, status: 'SENT' }
    open('LD758C_ID_0064_V1', state)
    expect(await screen.findByText(/等待盒子回报/)).toBeInTheDocument()
    state.status = 'APPLIED'
    api.mutate.mockResolvedValue({ revision: 5 })
    click('刷新上一笔任务')
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 5，要重新校准'))
    expect(paths()).toEqual([`/gateways/${ids.box}/address-changes/r/apply`])
  })

  it('写入已发出时关窗要确认；先不关时接着等结果', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      open('LD758C_ID_0064_V1')
      fireEvent.click(await screen.findByRole('button', { name: '下一步' }))
      await waitFor(() => expect(screen.getByRole('checkbox')).toBeEnabled())
      const state = { ...task, request_id: 'new', new_address: 3, status: 'SENT' }, before = api.read.getMockImplementation()!
      api.read.mockImplementation(async (path: string) => path.includes('/address-changes/new') ? { ...state } : before(path))
      api.mutate.mockImplementation(async (path: string) => path.includes('/apply') ? { revision: 5 } : { request_id: 'new', status: 'PENDING' })
      fireEvent.click(screen.getByRole('checkbox'))
      await waitFor(() => expect(screen.getByRole('button', { name: '改地址' })).toBeEnabled())
      click('改地址')
      const close = () => fireEvent.click(screen.getAllByRole('button', { name: '关闭' }).at(-1)!)
      close()
      expect(onClose).not.toHaveBeenCalled()
      expect(screen.getByText(/探头地址可能已经改了/)).toBeInTheDocument()
      click('先不关')
      close()
      click('仍然关掉')
      expect(onDone).toHaveBeenLastCalledWith(expect.stringContaining('探头地址可能已经改了'), { pending: true })
      state.status = 'APPLIED'
      await vi.advanceTimersByTimeAsync(2100)
      await waitFor(() => expect(onDone).toHaveBeenLastCalledWith('地址已改成 3，要重新校准'))
    } finally { vi.useRealTimers() }
  })

  it('写完自动存设置；存不上时说清楚，能再存，关掉前再确认', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      open('LD758C_ID_0064_V1')
      fireEvent.click(await screen.findByRole('button', { name: '下一步' }))
      await waitFor(() => expect(screen.getByRole('checkbox')).toBeEnabled())
      const reads = api.read.getMockImplementation()!
      api.read.mockImplementation(async (path: string) => path.includes('/address-changes/new') ? { ...task, request_id: 'new', new_address: 3, status: 'APPLIED' } : reads(path))
      let saved = false
      api.mutate.mockImplementation(async (path: string) => {
        if (!path.includes('/apply')) return { request_id: 'new', status: 'PENDING' }
        if (!saved) throw Object.assign(new Error('x'), { reasonCode: 'SCOPE_FORBIDDEN', status: 403 })
        return { revision: 5 }
      })
      fireEvent.click(screen.getByRole('checkbox'))
      await waitFor(() => expect(screen.getByRole('button', { name: '改地址' })).toBeEnabled())
      click('改地址')
      await vi.advanceTimersByTimeAsync(2100)
      expect(await screen.findByRole('button', { name: '再存一次' })).toBeEnabled()
      expect(screen.getByText(/盒子设置还没存，现在读不到数/)).toBeInTheDocument()
      expect(screen.getByRole('alert')).toHaveTextContent('没有权限')
      fireEvent.click(screen.getAllByRole('button', { name: '关闭' }).at(-1)!)
      expect(onDone).not.toHaveBeenCalled()
      expect(screen.getByRole('button', { name: '仍然关掉' })).toBeInTheDocument()
      click('先不关')
      saved = true
      click('再存一次')
      await waitFor(() => expect(onDone).toHaveBeenCalledWith('地址已改成 3，要重新校准'))
      expect(paths().at(-1)).toBe(`/gateways/${ids.box}/address-changes/new/apply`)
    } finally { vi.useRealTimers() }
  })
})
