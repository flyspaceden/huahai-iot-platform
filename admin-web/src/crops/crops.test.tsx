import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import CropsPage from './CropsPage'
import { setCropsTransport, type Crop } from './crops.api'

const crop = (over: Partial<Crop>): Crop => ({ crop_code: 'lychee', name: '荔枝', builtin: true, status: 'ACTIVE', sort_order: 10, version: 1, field_count: 0, has_cold_rule: true, ...over })
const LIST = [
  crop({}),
  crop({ crop_code: 'agarwood', name: '沉香', sort_order: 40, has_cold_rule: false, status: 'DISABLED', version: 2 }),
  crop({ crop_code: 'c_000000000001', name: '百香果', builtin: false, sort_order: 100, field_count: 2, has_cold_rule: false }),
  crop({ crop_code: 'c_000000000002', name: '火龙果', builtin: false, sort_order: 100, has_cold_rule: false }),
]

function serve(items: Crop[] = LIST) {
  const read = vi.fn(async () => ({ items }))
  const write = vi.fn(async (_path: string, _method: string, payload: Record<string, unknown>) => ({ ...crop({ crop_code: 'c_000000000003', builtin: false }), ...payload }))
  setCropsTransport({ read: read as never, write: write as never })
  return { read, write }
}
afterEach(() => setCropsTransport(null))
const rowOf = (name: string) => screen.getByRole('cell', { name: new RegExp(`^${name}`) }).closest('tr') as HTMLElement

it('列出作物：名称、低温判断、在用地块数、状态；内置作物没有改名和删除', async () => {
  serve()
  render(<CropsPage />)
  await screen.findByRole('cell', { name: /^荔枝/ })
  const lychee = within(rowOf('荔枝'))
  expect(lychee.getByText('有')).toBeInTheDocument()
  expect(lychee.getByText('在用')).toBeInTheDocument()
  expect(lychee.queryByRole('button', { name: /改名/ })).not.toBeInTheDocument()
  expect(lychee.queryByRole('button', { name: /删除/ })).not.toBeInTheDocument()
  expect(lychee.getByRole('button', { name: '停用荔枝' })).toBeInTheDocument()
  const agarwood = within(rowOf('沉香'))
  expect(agarwood.getByText('无')).toBeInTheDocument()
  expect(agarwood.getByText('停用')).toBeInTheDocument()
  expect(agarwood.getByRole('button', { name: '恢复沉香' })).toBeInTheDocument()
  expect(agarwood.queryByRole('button', { name: /删除/ })).not.toBeInTheDocument()
  expect(within(rowOf('火龙果')).getByRole('button', { name: '给火龙果改名' })).toBeInTheDocument()
})

it('有地块在用的作物：删除按钮不能点，并提示只能停用', async () => {
  serve()
  render(<CropsPage />)
  await screen.findByRole('cell', { name: /^百香果/ })
  const row = within(rowOf('百香果'))
  expect(row.getByText('2')).toBeInTheDocument()
  expect(row.getByRole('button', { name: '删除百香果' })).toBeDisabled()
  expect(row.getByText('还有地块在用，只能停用')).toBeInTheDocument()
  expect(within(rowOf('火龙果')).getByRole('button', { name: '删除火龙果' })).toBeEnabled()
})

it('新增作物只填名字，带幂等键；删除要先确认，再按版本号提交', async () => {
  const { write, read } = serve()
  render(<CropsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '新增作物' }))
  fireEvent.change(screen.getByLabelText(/作物名称/), { target: { value: ' 芒果 ' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('作物已新增。')).toBeInTheDocument()
  expect(write).toHaveBeenCalledWith('/crops', 'POST', { name: '芒果' }, expect.any(String))
  await waitFor(() => expect(read).toHaveBeenCalledTimes(2))

  fireEvent.click(within(rowOf('火龙果')).getByRole('button', { name: '删除火龙果' }))
  const dialog = await screen.findByRole('alertdialog', { name: '删除 火龙果？' })
  expect(write).toHaveBeenCalledTimes(1)
  fireEvent.click(within(dialog).getByRole('button', { name: '确认删除' }))
  expect(await screen.findByText('作物已删除。')).toBeInTheDocument()
  expect(write).toHaveBeenLastCalledWith('/crops/c_000000000002/delete', 'POST', { expected_version: 1 }, expect.any(String))
})

it('后端拒收时显示后端的中文原因', async () => {
  const { write } = serve()
  write.mockRejectedValueOnce(Object.assign(new Error('已经有同名作物 · trace_id=t1'), { reasonCode: 'CROP_NAME_TAKEN', status: 409 }))
  render(<CropsPage />)
  fireEvent.click(await screen.findByRole('button', { name: '新增作物' }))
  fireEvent.change(screen.getByLabelText(/作物名称/), { target: { value: '荔枝' } })
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent(/^已经有同名作物$/)
})
