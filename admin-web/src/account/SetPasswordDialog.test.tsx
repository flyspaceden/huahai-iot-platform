// 设置登录密码：两次输入、至少 8 位、不能有空格；成功轻提示。
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import SetPasswordDialog from './SetPasswordDialog'
import { ToastProvider } from '../design'

const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', mutate } }))

beforeEach(() => { mutate.mockReset() })

function mount(onClose = vi.fn()) {
  render(<ToastProvider><SetPasswordDialog open onClose={onClose} /></ToastProvider>)
  return onClose
}
const type = (first: string, second: string) => {
  fireEvent.change(screen.getByLabelText('新密码'), { target: { value: first } })
  fireEvent.change(screen.getByLabelText('再次输入'), { target: { value: second } })
}

it('rejects short or mismatched password', async () => {
  mount()
  type('abc123', 'abc123')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '设置密码' })) })
  expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('至少 8 位')
  type('abcd 1234', 'abcd 1234')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '设置密码' })) })
  expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('不能有空格')
  type('abcd1234', 'abcd12345')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '设置密码' })) })
  expect(within(screen.getByRole('dialog')).getByRole('alert')).toHaveTextContent('两次输入不一致')
  expect(mutate).not.toHaveBeenCalled()
})

it('calls setOwnPassword', async () => {
  mutate.mockResolvedValue({ status: 'PASSWORD_SET_SIGN_IN_REQUIRED', revoked_sessions: 1 })
  const onClose = mount()
  type('abcd1234', 'abcd1234')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '设置密码' })) })
  expect(mutate).toHaveBeenCalledWith('/auth/password/set', 'POST', { new_password: 'abcd1234' }, { idempotencyKey: expect.any(String) })
  expect(await screen.findByText('登录密码已设置，可以用手机号 + 密码登录')).toBeVisible()
  expect(onClose).toHaveBeenCalled()
})
