// 顶栏：短信开通的账号（/me 的 password_settable）显示“设置登录密码”，其余账号仍是“修改密码”。
import { render, screen, waitFor } from '@testing-library/react'
import AdminTopbar, { resetTopbarContext } from '../AdminTopbar'

const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, changePassword: vi.fn() } }))

beforeEach(() => { read.mockReset(); resetTopbarContext() })

const mount = () => render(<AdminTopbar user={{ displayName: '张建国' }} context="海丰水产" platformAdmin={false} onLogout={vi.fn()} onPasswordChanged={vi.fn()} />)

it('短信开通的账号显示“设置登录密码”，不显示需要旧密码的“修改密码”', async () => {
  read.mockImplementation(async (path: string) => path === '/me' ? { password_settable: true } : { items: [] })
  mount()
  expect(await screen.findByRole('button', { name: '设置登录密码' })).toBeVisible()
  expect(screen.queryByRole('button', { name: '修改密码' })).not.toBeInTheDocument()
})

it('其他账号保持“修改密码”；读不到 /me 时也保持原样', async () => {
  read.mockImplementation(async (path: string) => path === '/me' ? { password_settable: false } : { items: [] })
  mount()
  await waitFor(() => expect(read).toHaveBeenCalledWith('/me'))
  expect(screen.getByRole('button', { name: '修改密码' })).toBeVisible()
  expect(screen.queryByRole('button', { name: '设置登录密码' })).not.toBeInTheDocument()
})
