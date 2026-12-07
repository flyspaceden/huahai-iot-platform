// 顶栏：短信开通的账号（/me 的 password_settable）显示“设置登录密码”，其余账号仍是“修改密码”。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import AdminTopbar, { resetTopbarContext } from '../AdminTopbar'

const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, changePassword: vi.fn(), listLogins: async () => [] } }))

beforeEach(() => { read.mockReset(); resetTopbarContext() })

const openAccount = async () => { fireEvent.click(await screen.findByRole('button', { name: '我的账号' })) }
const mount = () => render(<AdminTopbar user={{ displayName: '示例负责人' }} context="海丰水产" platformAdmin={false} onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)

it('短信开通的账号在“我的账号”里显示“设置新密码”，打开设置登录密码', async () => {
  read.mockImplementation(async (path: string) => path === '/me' ? { password_settable: true } : { items: [] })
  mount()
  await waitFor(() => expect(read).toHaveBeenCalledWith('/me'))
  await openAccount()
  fireEvent.click(await screen.findByRole('button', { name: '设置新密码' }))
  expect(await screen.findByRole('dialog', { name: '设置登录密码' })).toBeVisible()
})

it('其他账号在“我的账号”里显示“修改”；读不到 /me 时也保持原样', async () => {
  read.mockImplementation(async (path: string) => path === '/me' ? { password_settable: false } : { items: [] })
  mount()
  await waitFor(() => expect(read).toHaveBeenCalledWith('/me'))
  await openAccount()
  fireEvent.click(await screen.findByRole('button', { name: '修改' }))
  expect(await screen.findByRole('dialog', { name: '修改密码' })).toBeVisible()
  expect(screen.queryByRole('dialog', { name: '设置登录密码' })).not.toBeInTheDocument()
})
