// 超级管理员抽屉：名单（姓名、脱敏手机号、微信状态）与“添加超级管理员”。
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import SuperAdminsDrawer from './SuperAdminsDrawer'
import { AdminRequestError } from '../api/http'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const items = [
  { user_id: 'u-1', display_name: '张建国', phone_masked: '+86138****0000', wechat_bound: true, status: 'ACTIVE' },
  { user_id: 'u-2', display_name: '李卫东', phone_masked: '+86139****1111', wechat_bound: false, status: 'ACTIVE' },
]

beforeEach(() => { read.mockReset(); mutate.mockReset() })

it('lists super admins with wechat state', async () => {
  read.mockResolvedValue({ items })
  render(<SuperAdminsDrawer open organization={{ id: 'o1', name: '海丰水产' }} canAdd onClose={vi.fn()} />)
  expect(screen.getByRole('dialog', { name: '超级管理员 · 海丰水产' })).toBeInTheDocument()
  const list = await screen.findByRole('list', { name: '超级管理员名单' })
  expect(read).toHaveBeenCalledWith('/organizations/o1/super-admins')
  const rows = within(list).getAllByRole('listitem')
  expect(rows).toHaveLength(2)
  expect(within(rows[0]).getByText('张建国')).toBeVisible()
  expect(within(rows[0]).getByText('138****0000')).toBeVisible()
  expect(within(rows[0]).getByText('微信已绑定')).toBeVisible()
  expect(within(rows[1]).getByText('未登录过')).toBeVisible()
})

it('读取失败显示原因与重试，不显示成没有人', async () => {
  read.mockRejectedValueOnce(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE')).mockResolvedValueOnce({ items: [] })
  render(<SuperAdminsDrawer open organization={{ id: 'o1', name: '海丰水产' }} canAdd onClose={vi.fn()} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('服务暂未连接')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重试' })) })
  expect(await screen.findByText('还没有超级管理员')).toBeVisible()
})

it('adds a super admin and shows done card', async () => {
  read.mockResolvedValue({ items: items.slice(0, 1) })
  mutate.mockResolvedValue({ user_id: 'u-3', display_name: '王小明', phone_masked: '+86136****2222', reused: false })
  const onChanged = vi.fn()
  render(<SuperAdminsDrawer open organization={{ id: 'o1', name: '海丰水产' }} canAdd onClose={vi.fn()} onChanged={onChanged} />)
  await screen.findByRole('list', { name: '超级管理员名单' })
  fireEvent.click(screen.getByRole('button', { name: '添加超级管理员' }))
  fireEvent.change(screen.getByLabelText('姓名'), { target: { value: '王小明' } })
  fireEvent.change(screen.getByLabelText('手机号'), { target: { value: '13600002222' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '添加' })) })
  expect(mutate).toHaveBeenCalledWith('/organizations/o1/super-admins', 'POST', { name: '王小明', phone: '13600002222' }, { idempotencyKey: expect.any(String) })
  expect(await screen.findByText('王小明 已添加为超级管理员')).toBeVisible()
  expect(screen.getByText('136****2222')).toBeVisible()
  expect(onChanged).toHaveBeenCalled()
  read.mockResolvedValue({ items: [...items.slice(0, 1), { user_id: 'u-3', display_name: '王小明', phone_masked: '+86136****2222', wechat_bound: false, status: 'ACTIVE' }] })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '完成' })) })
  const list = await screen.findByRole('list', { name: '超级管理员名单' })
  expect(within(list).getAllByRole('listitem')).toHaveLength(2)
})

it('不能添加时不显示添加按钮', async () => {
  read.mockResolvedValue({ items })
  render(<SuperAdminsDrawer open organization={{ id: 'o1', name: '海丰水产' }} canAdd={false} onClose={vi.fn()} />)
  await screen.findByRole('list', { name: '超级管理员名单' })
  expect(screen.queryByRole('button', { name: '添加超级管理员' })).not.toBeInTheDocument()
})
