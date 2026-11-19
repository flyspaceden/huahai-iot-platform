// 通用变更面板（MutationPanel）迁到 design 组件后：字段、确认、提交、错误与成功提示的行为不变。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MutationPanel } from './governanceShared'

const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read: vi.fn(), mutate } }))

beforeEach(() => { mutate.mockReset().mockResolvedValue({}) })

const fields = [
  { name: 'reason', label: '变更原因', required: true },
  { name: 'level', label: '级别', kind: 'select' as const, options: ['HIGH', 'LOW'] },
  { name: 'count', label: '数量', kind: 'number' as const },
]

it('用 design 组件渲染字段与主按钮，高风险需先勾选确认，提交时带上数值与版本', async () => {
  const onSuccess = vi.fn()
  render(<MutationPanel initialOpen title="停用网关" path="/gateways/gw-1/transition" method="POST" version={3} fields={fields} highRisk impact="本网关全部通道" enabled onSuccess={onSuccess} />)
  const panel = document.querySelector('details.ds-mutation')!
  expect(panel).toHaveAttribute('open')
  expect(screen.getByLabelText('变更原因')).toHaveClass('ds-input')
  expect(screen.getByLabelText('级别')).toHaveClass('ds-select__control')
  expect(screen.getByLabelText('数量')).toHaveAttribute('inputmode', 'decimal')
  const submit = screen.getByRole('button', { name: '提交申请' })
  expect(submit).toHaveClass('ds-btn', 'ds-btn--primary')
  // 必填校验
  fireEvent.click(submit)
  expect(await screen.findByRole('alert')).toHaveTextContent('变更原因不能为空')
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '更换设备' } })
  fireEvent.change(screen.getByLabelText('级别'), { target: { value: 'HIGH' } })
  fireEvent.change(screen.getByLabelText('数量'), { target: { value: '2' } })
  // 高风险确认
  fireEvent.click(submit)
  expect(await screen.findByRole('alert')).toHaveTextContent('请先确认影响范围和审批责任')
  fireEvent.click(screen.getByLabelText(/我确认本次操作影响范围为：本网关全部通道/))
  fireEvent.click(submit)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const [path, method, payload, options] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/gateways/gw-1/transition', 'POST'])
  expect(payload).toEqual({ reason: '更换设备', level: 'HIGH', count: 2, version: 3 })
  expect(typeof options.idempotencyKey).toBe('string')
  expect(await screen.findByRole('status')).toHaveTextContent('停用网关已提交')
  expect(onSuccess).toHaveBeenCalled()
})

it('提交中主按钮显示“正在提交…”且禁用，防止重复提交', async () => {
  let release: () => void = () => undefined
  mutate.mockImplementation(() => new Promise<void>(resolve => { release = resolve }))
  render(<MutationPanel initialOpen title="修改名称" path="/stations/s1" method="PATCH" version={1} fields={[{ name: 'name', label: '名称' }]} impact="" enabled />)
  fireEvent.change(screen.getByLabelText('名称'), { target: { value: '新名称' } })
  fireEvent.click(screen.getByRole('button', { name: '提交修改' }))
  const busy = await screen.findByRole('button', { name: '正在提交…' })
  expect(busy).toBeDisabled()
  expect(busy).toHaveAttribute('aria-busy', 'true')
  release()
  await screen.findByRole('button', { name: '提交修改' })
})
