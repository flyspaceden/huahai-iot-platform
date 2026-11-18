import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { AdminPondContext, type AdminPondValue } from './AdminPondContext'
import MqttWorkspace from './MqttWorkspace'
import type { Gateway, Station } from './types'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station: Station = { id: 'station-a', code: 'A', name: '本地基地', organization: '本地公司', organizationId: 'org-a', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount: 1, sensorCount: 1 }
const gateway: Gateway = { id: 'gw-a', stationId: 'station-a', code: 'GW01', name: '本地盒子', stationCode: 'A', serialNo: '', status: '正常', firmware: '', lastSeen: '', source: 'DEVICE' }
const unit = '81000000-0000-4000-8000-000000000001'
const snapshot = (unitId = unit, identities: unknown[] = []) => ({ unit_id: unitId, identities, requests: [], actions: { request: true }, deployment_ready: true, endpoint: null })
const identity = { gateway_id: gateway.id, gateway_code: gateway.code, node_id: 'node', status: 'ACTIVE', sync_status: 'SYNCED', credential_version: 1, expires_at: null, latest_received_at: null, latest_stored_at: null }
function context(loading = false, key = 'A', unitId = unit): AdminPondValue {
  return { scope: {}, scopeKey: key, unit: { unit_id: unitId, station_id: station.id!, organization_id: station.organizationId!, code: '1', name: key + '塘', status: 'ACTIVE' }, station, gateways: [], gatewaysLoading: loading, gatewaysError: '', canWrite: true, isCurrent: () => true, refresh: vi.fn() }
}
function page(value: AdminPondValue, gateways: Gateway[]) {
  return <AdminPondContext.Provider value={value}><MqttWorkspace station={station} gateways={gateways} roles={['PLATFORM_SUPER_ADMIN']} /></AdminPondContext.Provider>
}
beforeEach(() => { read.mockReset(); mutate.mockReset() })

it('塘已选但盒子目录还在读取时不提前验证空闭包，目录就绪再读取一次', async () => {
  read.mockResolvedValue(snapshot(unit, [identity]))
  const pending = context(true), view = render(page(pending, []))
  await act(async () => {})
  expect(read).not.toHaveBeenCalled()
  expect(screen.getByRole('status')).toHaveTextContent('正在读取接入记录')
  view.rerender(page({ ...pending, gatewaysLoading: false }, [gateway]))
  await screen.findByRole('heading', { name: '申请记录' })
  expect(read).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.getByRole('option', { name: /本地盒子/ })).toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})

it('同塘目录晚到会取消旧读取并重读，迟到旧结果不能覆盖当前目录', async () => {
  let finish!: (value: unknown) => void
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue(snapshot(unit, [identity]))
  const value = context(), view = render(page(value, []))
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
  const firstSignal = read.mock.calls[0][1] as AbortSignal
  view.rerender(page(value, [gateway]))
  await screen.findByRole('heading', { name: '申请记录' })
  expect(firstSignal.aborted).toBe(true)
  expect(read).toHaveBeenCalledTimes(2)
  await act(async () => finish(snapshot('other-unit', [{ ...identity, gateway_code: '旧结果不可见' }])))
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(screen.queryByText('旧结果不可见')).not.toBeInTheDocument()
  expect(mutate).not.toHaveBeenCalled()
})

it('切塘立即取消旧请求，旧作用域响应不出现在新塘', async () => {
  let finish!: (value: unknown) => void
  read.mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValue(snapshot('81000000-0000-4000-8000-000000000002'))
  const view = render(page(context(), [gateway]))
  await waitFor(() => expect(read).toHaveBeenCalledTimes(1))
  const firstSignal = read.mock.calls[0][1] as AbortSignal
  view.rerender(page(context(false, 'B', '81000000-0000-4000-8000-000000000002'), []))
  await screen.findByRole('heading', { name: '申请记录' })
  expect(firstSignal.aborted).toBe(true)
  expect(read.mock.calls[1][0]).toContain('unit_id=81000000-0000-4000-8000-000000000002')
  await act(async () => finish(snapshot(unit, [identity])))
  expect(screen.queryByText('凭证有效')).not.toBeInTheDocument()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('目录再次刷新时清掉旧结果，卸载后取消还未完成的只读请求', async () => {
  read.mockResolvedValueOnce(snapshot(unit, [identity])).mockImplementation(() => new Promise(() => {}))
  const value = context(), view = render(page(value, [gateway]))
  await screen.findByText('凭证有效')
  view.rerender(page({ ...value, gatewaysLoading: true }, []))
  expect(screen.queryByText('凭证有效')).not.toBeInTheDocument()
  expect(read).toHaveBeenCalledTimes(1)
  view.rerender(page({ ...value, gatewaysLoading: false }, []))
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))
  const signal = read.mock.calls[1][1] as AbortSignal
  view.unmount(); expect(signal.aborted).toBe(true)
})

it('合法空目录可读取空申请，已知空范围不会一直显示加载', async () => {
  read.mockResolvedValue(snapshot())
  render(page(context(), []))
  await screen.findByText('暂无接入申请。')
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  expect(read).toHaveBeenCalledTimes(1)
})

it('手动刷新只取消上次读取；读取失败不提示用户重发申请', async () => {
  read.mockRejectedValueOnce(new Error('network')).mockResolvedValue(snapshot(unit, [identity]))
  render(page(context(), [gateway]))
  expect(await screen.findByRole('alert')).toHaveTextContent('暂时无法读取接入记录')
  expect(screen.getByRole('alert')).not.toHaveTextContent('重复创建申请')
  const failedSignal = read.mock.calls[0][1] as AbortSignal
  fireEvent.click(screen.getByRole('button', { name: '刷新接入状态' }))
  await screen.findByRole('heading', { name: '申请记录' })
  expect(failedSignal.aborted).toBe(true)
  expect(mutate).not.toHaveBeenCalled()
})
