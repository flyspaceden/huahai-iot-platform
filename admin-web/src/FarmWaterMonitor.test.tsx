import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmWaterMonitor, { type FarmWaterSnapshot } from './FarmWaterMonitor'
import { FarmRequestError, type FarmClient } from './api/farm'

const units = [{ unit_id: 'unit-a', station_id: 'station-a', name: '一号塘' }], stations = [{ station_id: 'station-a', name: '青山基地' }]
const saved: FarmWaterSnapshot = { state: 'AVAILABLE', station_id: 'station-a', unit_id: 'unit-a', source_type: 'DEVICE', data_truth: 'FIELD_UNVERIFIED', purpose: 'COMMISSIONING', evaluation_mode: 'ON_REFRESH', read_only: true, config_version: 2, state_version: 4, saved_at: '2026-10-16T00:00:00Z', retention_limit: 100, history_complete: false, has_more: false, next_cursor: null, items: [{ event_id: 'event', kind: 'DO', label: '溶氧联调保存事件', message: '按已保存联调状态展示', status: 'OPEN', triggered_at: '2026-10-15T23:00:00Z', resolved_at: null, evidence: { point_id: 'point', gateway_id: 'gateway', channel_id: 'channel', config_revision: 7, binding_revision: 2, association_basis: 'POINT_BINDING_AT_EVENT' } }] }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient

it('仅用新农事GET读取已保存联调事实，保留未核验、保存时间与不完整保留范围', async () => {
  const request = vi.fn().mockResolvedValue(saved)
  render(<FarmWaterMonitor client={clientFor(request)} company="A" units={units} stations={stations} allowed />)
  expect(request).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-a' } })
  expect(await screen.findByText('溶氧联调保存事件')).toBeVisible()
  expect(screen.getByText('现场设备，现场未核验')).toBeVisible()
  expect(screen.getByText('水质联调；大屏刷新时评估')).toBeVisible()
  expect(screen.queryByText(/DEVICE|FIELD_UNVERIFIED|COMMISSIONING|ON_REFRESH/)).not.toBeInTheDocument()
  expect(screen.getByText(/历史不完整，不提供完整历史分页/)).toBeVisible()
  expect(screen.getByText('最后保存时间（本机时区）').nextElementSibling).toHaveTextContent(/2026/)
  expect(request).toHaveBeenCalledWith('/organizations/A/units/unit-a/water-monitor', 'GET', undefined, expect.any(AbortSignal))
  fireEvent.click(screen.getByRole('button', { name: '读取最新已保存状态' }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(request.mock.calls.every(call => call[1] === 'GET' && !String(call[0]).includes('/admin/'))).toBe(true)
  expect(screen.queryByRole('button', { name: /关闭|反馈|确认报警/ })).not.toBeInTheDocument()
})
it.each([['FROZEN_CHANNEL_POINT', '事件发生时的通道与测点绑定'], ['UNRESOLVED_POINT', '测点归属尚未确认'], ['NEW_ASSOCIATION_CODE', '关联依据待核对']])('关联依据%s显示中文，并保留测点编号', async (basis, label) => {
  const request = vi.fn().mockResolvedValue({ ...saved, items: [{ ...saved.items[0], label: '', status: 'NEW_EVENT_STATE', evidence: { ...saved.items[0].evidence, association_basis: basis } }] })
  render(<FarmWaterMonitor client={clientFor(request)} company="A" units={units} stations={stations} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-a' } })
  expect(await screen.findByText('水质联调事件')).toBeVisible()
  expect(screen.getByText('事件状态待核对')).toBeVisible()
  fireEvent.click(screen.getByText('关联证据（只读）'))
  expect(screen.getByText(label)).toBeVisible()
  expect(screen.getByText('point')).toBeVisible()
  expect(screen.queryByText('NEW_EVENT_STATE')).not.toBeInTheDocument()
  expect(screen.queryByText(basis)).not.toBeInTheDocument()
})
it('未配置必须说明未保存，不将缺失状态显示为正常无报警', async () => {
  const request = vi.fn().mockResolvedValue({ ...saved, state: 'NOT_CONFIGURED', reason_code: 'MONITOR_NOT_CONFIGURED', saved_at: null, config_version: null, state_version: null, items: [] })
  render(<FarmWaterMonitor client={clientFor(request)} company="A" units={units} stations={stations} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-a' } })
  expect(await screen.findByText(/大屏尚未保存该基地/)).toHaveTextContent('未保存不代表水质正常或没有报警')
  expect(screen.getByText('最后保存时间（本机时区）').nextElementSibling).toHaveTextContent('未保存')
  expect(screen.queryByText('水质正常', { exact: true })).not.toBeInTheDocument()
})
it('功能未授权不读取；全基地读取被拒绝时保留错误，不回退为塘级正常', async () => {
  const request = vi.fn().mockRejectedValue(new FarmRequestError('SCOPE_FORBIDDEN', '没有全基地授权', 403)), client = clientFor(request)
  const page = render(<FarmWaterMonitor client={client} company="A" units={units} stations={stations} allowed={false} />)
  expect(request).not.toHaveBeenCalled()
  page.rerender(<FarmWaterMonitor client={client} company="A" units={units} stations={stations} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调查看范围'), { target: { value: 'station' } })
  fireEvent.change(screen.getByLabelText('水质联调基地'), { target: { value: 'station-a' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('当前账号没有此公司或资源的操作权限')
  expect(request.mock.calls[0][0]).toBe('/organizations/A/stations/station-a/water-monitor')
  expect(screen.queryByText('溶氧联调保存事件')).not.toBeInTheDocument()
})
it('切换公司后丢弃迟到的旧事件回包', async () => {
  let resolve!: (value: FarmWaterSnapshot) => void
  const request = vi.fn().mockImplementationOnce(() => new Promise(complete => { resolve = complete })).mockResolvedValue({ ...saved, station_id: 'station-b', unit_id: 'unit-b', items: [{ ...saved.items[0], label: 'B公司已保存事件' }] }), client = clientFor(request)
  const page = render(<FarmWaterMonitor client={client} company="A" units={units} stations={stations} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-a' } })
  page.rerender(<FarmWaterMonitor client={client} company="B" units={[{ unit_id: 'unit-b', station_id: 'station-b', name: 'B塘' }]} stations={[]} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-b' } })
  expect(await screen.findByText('B公司已保存事件')).toBeVisible()
  await act(async () => resolve(saved))
  expect(screen.queryByText('溶氧联调保存事件')).not.toBeInTheDocument()
  expect(screen.getByText('B公司已保存事件')).toBeVisible()
})
it('响应资源与当前单元不符时不展示其它单元的事件', async () => {
  const request = vi.fn().mockResolvedValue({ ...saved, unit_id: 'other-unit', items: [{ ...saved.items[0], label: '其它单元的私有事件' }] })
  render(<FarmWaterMonitor client={clientFor(request)} company="A" units={units} stations={stations} allowed />)
  fireEvent.change(screen.getByLabelText('水质联调生产单元'), { target: { value: 'unit-a' } })
  expect(await screen.findByRole('alert')).toHaveTextContent('回执不完整')
  expect(screen.queryByText('其它单元的私有事件')).not.toBeInTheDocument()
})
