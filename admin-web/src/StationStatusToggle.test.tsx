import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { webcrypto } from 'node:crypto'
import StationStatusToggle from './StationStatusToggle'
const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', mutate } }))
beforeEach(() => { mutate.mockReset(); vi.stubGlobal('crypto', webcrypto) })
afterEach(() => vi.unstubAllGlobals())
it('点击开关带版本与幂等键，服务端确认后显示启用', async () => {
  mutate.mockResolvedValue({ status: 'ACTIVE', version: 2 })
  render(<StationStatusToggle code="BASE" name="新基地" status="INACTIVE" version={1} allowed onRefresh={vi.fn()} />)
  const toggle = screen.getByRole('switch', { name: '新基地的启用状态' })
  expect(toggle).toHaveAttribute('aria-checked', 'false')
  fireEvent.click(toggle)
  await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  expect(mutate).toHaveBeenCalledWith('/stations/BASE/transition', 'POST', { target_status: 'ACTIVE', version: 1 }, expect.objectContaining({ version: 1, idempotencyKey: expect.any(String) }))
})
it('未确认结果保留原请求，重试不会反向关闭或换键', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }).mockResolvedValueOnce({ status: 'ACTIVE', version: 2 })
  render(<StationStatusToggle code="BASE" name="新基地" status="INACTIVE" version={1} allowed onRefresh={vi.fn()} />)
  const toggle = screen.getByRole('switch')
  fireEvent.click(toggle); await screen.findByRole('alert'); expect(toggle).toHaveAttribute('aria-checked', 'false')
  fireEvent.click(toggle); await waitFor(() => expect(toggle).toHaveAttribute('aria-checked', 'true'))
  expect(mutate.mock.calls[0]).toEqual(mutate.mock.calls[1])
})
it('只读和维护状态禁用开关，冲突不假报启用', async () => {
  const { rerender } = render(<StationStatusToggle code="BASE" name="基地" status="INACTIVE" version={1} allowed={false} onRefresh={vi.fn()} />)
  expect(screen.getByRole('switch')).toBeDisabled()
  rerender(<StationStatusToggle code="BASE" name="基地" status="MAINTENANCE" version={1} allowed onRefresh={vi.fn()} />)
  expect(screen.getByRole('switch')).toBeDisabled()
  rerender(<StationStatusToggle code="BASE" name="基地" status="INACTIVE" version={2} allowed onRefresh={vi.fn()} />)
  mutate.mockRejectedValue({ reasonCode: 'VERSION_CONFLICT' }); fireEvent.click(screen.getByRole('switch'))
  await screen.findByText(/状态未切换/);expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'false')
})

it('刷新已经确认启用后，迟到网络失败不再提示旧请求重试', async () => {
  let reject!: (error: unknown) => void
  mutate.mockImplementation(() => new Promise((_, failure) => { reject = failure }))
  const { rerender } = render(<StationStatusToggle code="BASE" name="基地" status="INACTIVE" version={1} allowed onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('switch'))
  rerender(<StationStatusToggle code="BASE" name="基地" status="ACTIVE" version={2} allowed onRefresh={vi.fn()} />)
  await act(async () => reject({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }))
  expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true')
  expect(screen.queryByText(/原请求重试/)).not.toBeInTheDocument()
  expect(screen.getByText(/状态已有更新/)).toBeInTheDocument()
  expect(mutate).toHaveBeenCalledTimes(1)
})
it.each([
  ['STATION_ACTIVE_GATEWAYS_PRESENT', /名下还有盒子/],
  ['STATION_GATEWAYS_INSTALLED_ELSEWHERE', /现在装在别的基地/],
])('还有盒子的基地保留启用状态，明确说明不能停用：%s', async (reasonCode, sentence) => {
  mutate.mockRejectedValue({ reasonCode })
  render(<StationStatusToggle code="BASE" name="基地" status="ACTIVE" version={2} allowed onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('switch'))
  await screen.findByText(sentence)
  expect(screen.getByRole('switch')).toHaveAttribute('aria-checked', 'true')
  expect(screen.queryByText(/原请求重试/)).not.toBeInTheDocument()
})
