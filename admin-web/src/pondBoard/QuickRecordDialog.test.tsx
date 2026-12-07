import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { FarmClient, FarmRequestError } from '../api/farm'
import type { PondCard } from './api'
import QuickRecordDialog from './QuickRecordDialog'

const stocked: PondCard = {
  unit_id: 'u1', station_id: 's1', group_id: null, name: '1号塘', code: null, responsible: true, status: 'STOCKED',
  cycle: { cycle_id: 'c1', species: '草鱼', opened_at: '2026-10-01T00:00:00Z', days: 20, opening_balance: false,
    fish_per_jin: null, conflict: false, stock: { count: '100', weight_kg: null, basis: 'EXACT' }, unreconciled_feeds: 0 },
  today: { date: '2026-10-20', feed_kg: null, mortality_count: null, record_count: 0 },
}
const species = [{ species_id: 'sp1', name: '草鱼' }]

function mount(kind: Parameters<typeof QuickRecordDialog>[0]['kind'], pond = stocked) {
  const client = new FarmClient()
  const request = vi.spyOn(client, 'request')
  const saved = vi.fn()
  render(<QuickRecordDialog client={client} org="o1" pond={pond} kind={kind} species={species}
    feedProducts={[{ product_id: 'p1', name: '膨化料', brand: '示例饲料' }]} ponds={[pond]} onClose={vi.fn()} onSaved={saved} />)
  return { request, saved }
}

beforeEach(() => localStorage.clear())

it('喂料只填饲料和公斤即可保存，选中已有饲料时带产品编号，并记住上次用量', async () => {
  const { request, saved } = mount('FEED')
  request.mockResolvedValue({ record_id: 'r1', cycle_id: 'c1' })
  fireEvent.change(screen.getByLabelText('饲料'), { target: { value: '示例饲料 膨化料' } })
  fireEvent.change(screen.getByLabelText('喂了多少（公斤）'), { target: { value: '25' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(saved).toHaveBeenCalledWith('1号塘：已记喂料 25 公斤'))
  const body = request.mock.calls[0][2] as Record<string, unknown>
  expect(request.mock.calls[0][0]).toBe('/organizations/o1/production/events')
  expect(body).toMatchObject({ event_type: 'FEED', cycle_id: 'c1', feed_items: [{ product_id: 'p1', quantity_kg: '25' }] })
  expect(typeof body.client_command_id).toBe('string')
  expect(JSON.parse(localStorage.getItem('huahai.pond.last-feed.u1') || '{}')).toEqual({ name: '示例饲料 膨化料', kg: '25' })
})

it('喂料没填公斤时直接提示，不发请求', async () => {
  const { request } = mount('FEED')
  fireEvent.change(screen.getByLabelText('饲料'), { target: { value: '自配料' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请填写喂了多少公斤')
  expect(request).not.toHaveBeenCalled()
})

it('网络失败自动用同一操作编号重试，成功后只算一次', async () => {
  const { request, saved } = mount('MORTALITY')
  request
    .mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', 'x'))
    .mockResolvedValueOnce({ record_id: 'r1', cycle_id: 'c1' })
  fireEvent.change(screen.getByLabelText('尾数'), { target: { value: '3' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(saved).toHaveBeenCalled(), { timeout: 3000 })
  const ids = request.mock.calls.map(call => (call[2] as { client_command_id: string }).client_command_id)
  expect(ids).toHaveLength(2)
  expect(ids[0]).toBe(ids[1])
})

it('放苗遇到上一轮没结束时让用户选择；选“结束上一轮”先结束再放苗', async () => {
  const { request, saved } = mount('STOCK')
  request
    .mockRejectedValueOnce(new FarmRequestError('OPEN_CYCLE_EXISTS', '这口塘还有未结束的养殖', 409))
    .mockResolvedValue({ record_id: 'r', cycle_id: 'c2' })
  fireEvent.change(screen.getByLabelText('尾数'), { target: { value: '500' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  fireEvent.click(await screen.findByRole('button', { name: /结束上一轮再放苗/ }))
  await waitFor(() => expect(saved).toHaveBeenCalledWith('1号塘：已放苗'))
  const kinds = request.mock.calls.map(call => (call[2] as { event_type: string }).event_type)
  expect(kinds).toEqual(['STOCK', 'CLOSE_CYCLE', 'STOCK'])
  const last = request.mock.calls[2][2] as Record<string, unknown>
  expect(last.join_open_cycle).toBeUndefined()
})

it('放苗选“加入本轮”时明确带上加入标记', async () => {
  const { request } = mount('STOCK')
  request
    .mockRejectedValueOnce(new FarmRequestError('OPEN_CYCLE_EXISTS', 'x', 409))
    .mockResolvedValue({ record_id: 'r', cycle_id: 'c1' })
  fireEvent.change(screen.getByLabelText('尾数'), { target: { value: '50' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  fireEvent.click(await screen.findByRole('button', { name: /算同一轮/ }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(request.mock.calls[1][2]).toMatchObject({ event_type: 'STOCK', join_open_cycle: true })
})

it('期初建账标为估算并带规格', async () => {
  const empty = { ...stocked, status: 'EMPTY' as const, cycle: null }
  const { request } = mount('OPENING', empty)
  request.mockResolvedValue({ record_id: 'r', cycle_id: 'c' })
  fireEvent.change(screen.getByLabelText('尾数'), { target: { value: '2000' } })
  fireEvent.change(screen.getByLabelText('规格（每斤多少尾，可不填）'), { target: { value: '4' } })
  fireEvent.change(screen.getByLabelText('大概哪天放的苗'), { target: { value: '2026-09-01' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(request).toHaveBeenCalled())
  expect(request.mock.calls[0][2]).toMatchObject({
    event_type: 'STOCK', opening_balance: true, measurement_basis: 'ESTIMATED', count: '2000', fish_per_jin: '4',
    occurred_at: '2026-09-01T08:00:00+08:00',
  })
})

it('捕捞勾选清塘时随后结束本轮', async () => {
  const { request, saved } = mount('HARVEST')
  request.mockResolvedValue({ record_id: 'r', cycle_id: 'c1' })
  fireEvent.change(screen.getByLabelText('重量（公斤）'), { target: { value: '800' } })
  fireEvent.click(screen.getByLabelText('这次捕完清塘（结束本轮养殖）'))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(saved).toHaveBeenCalledWith('1号塘：已记捕捞，本轮养殖已结束'))
  expect(request.mock.calls.map(call => (call[2] as { event_type: string }).event_type)).toEqual(['HARVEST', 'CLOSE_CYCLE'])
})

it('“加苗”直接加入本轮，不再追问', async () => {
  const { request, saved } = mount('ADD')
  request.mockResolvedValue({ record_id: 'r', cycle_id: 'c1' })
  fireEvent.change(screen.getByLabelText('尾数'), { target: { value: '300' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  await waitFor(() => expect(saved).toHaveBeenCalledWith('1号塘：已加苗'))
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][2]).toMatchObject({ event_type: 'STOCK', join_open_cycle: true, count: '300' })
})
