import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { StrictMode } from 'react'
import { UserCreator } from './UserCreator'
import type { AdminSnapshot } from './types'

const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', mutate } }))
const data = {
  organizations: [{ id: 'org-a', name: '甲机构' }, { id: 'org-b', name: '乙机构' }, { id: '', name: '无标识机构' }],
  stations: [{ id: 'station-a', organizationId: 'org-a', name: '甲基地', organization: '甲机构' }, { id: 'station-b', organizationId: 'org-b', name: '乙基地', organization: '乙机构' }],
} as AdminSnapshot
function fill() {
  fireEvent.change(screen.getByLabelText('新账号登录名'), { target: { value: 'operator-1' } })
  fireEvent.change(screen.getByLabelText('新账号显示名称'), { target: { value: '操作人员' } })
  fireEvent.change(screen.getByLabelText('新账号初始密码'), { target: { value: 'only-test-password' } })
}
beforeEach(() => { mutate.mockReset(); mutate.mockResolvedValue({ user_id: 'created-user', status: 'PENDING', roles: [] }) })

it('中文选择提交真实范围ID，机构选择不自动全选基地', async () => {
  const refresh = vi.fn()
  render(<UserCreator data={data} onRefresh={refresh} />)
  fill()
  expect(screen.queryByLabelText('无标识机构')).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('甲机构'))
  expect(screen.getByLabelText('甲基地（甲机构）')).not.toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请明确选择至少一个基地')
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.click(screen.getByLabelText('甲基地（甲机构）'))
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/users', 'POST', { login_name: 'operator-1', display_name: '操作人员', password: 'only-test-password', organization_ids: ['org-a'], station_ids: ['station-a'] }, expect.objectContaining({ idempotencyKey: expect.any(String) })))
  expect(await screen.findByRole('status')).toHaveTextContent('尚未授予业务角色')
  expect(screen.getByLabelText('新账号初始密码')).toHaveValue('')
  expect(refresh).toHaveBeenCalledTimes(1)
})

it('取消机构会清除下属基地，不复制到另一机构', async () => {
  render(<UserCreator data={data} onRefresh={vi.fn()} />)
  fill()
  fireEvent.click(screen.getByLabelText('甲机构'))
  fireEvent.click(screen.getByLabelText('甲基地（甲机构）'))
  fireEvent.click(screen.getByLabelText('甲机构'))
  expect(screen.queryByLabelText('甲基地（甲机构）')).not.toBeInTheDocument()
  fireEvent.click(screen.getByLabelText('乙机构'))
  expect(screen.getByLabelText('乙基地（乙机构）')).not.toBeChecked()
  fireEvent.click(screen.getByLabelText('乙基地（乙机构）'))
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  await waitFor(() => expect(mutate.mock.calls[0][2]).toMatchObject({ organization_ids: ['org-b'], station_ids: ['station-b'] }))
})

it('网络不确定时锁定内容并用同一幂等键确认原请求', async () => {
  mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
  render(<StrictMode><UserCreator data={data} onRefresh={vi.fn()} /></StrictMode>)
  fill()
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  await screen.findByText(/创建结果尚未确认/)
  expect(screen.getByLabelText('新账号登录名')).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '确认原请求结果' }))
  await screen.findByRole('status')
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[0])
})

it('正在请求时不可重复提交，允许显式创建无业务范围账号', async () => {
  let resolve!: (value: unknown) => void
  mutate.mockImplementation(() => new Promise(r => { resolve = r }))
  render(<UserCreator data={data} onRefresh={vi.fn()} />)
  fill()
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  fireEvent.click(screen.getByRole('button', { name: '正在创建…' }))
  expect(mutate).toHaveBeenCalledTimes(1)
  expect(mutate.mock.calls[0][2]).toMatchObject({ organization_ids: [], station_ids: [] })
  await act(async () => resolve({ user_id: 'new' }))
})

it('服务端范围更新后不提交失效的选择', async () => {
  const { rerender } = render(<UserCreator data={data} onRefresh={vi.fn()} />)
  fill()
  fireEvent.click(screen.getByLabelText('甲机构'))
  fireEvent.click(screen.getByLabelText('甲基地（甲机构）'))
  rerender(<UserCreator data={{ ...data, stations: [] }} onRefresh={vi.fn()} />)
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('所选范围已变化')
  expect(mutate).not.toHaveBeenCalled()
})

it('程序提交也检查初始密码长度，登录失效通知统一处理', async () => {
  const ended = vi.fn(); window.addEventListener('huahai-admin-session-ended', ended)
  render(<UserCreator data={data} onRefresh={vi.fn()} />)
  fill()
  fireEvent.change(screen.getByLabelText('新账号初始密码'), { target: { value: 'short' } })
  fireEvent.submit(screen.getByRole('button', { name: '创建账号' }).closest('form')!)
  expect(await screen.findByRole('alert')).toHaveTextContent('12–1024')
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('新账号初始密码'), { target: { value: 'only-test-password' } })
  mutate.mockRejectedValueOnce({ reasonCode: 'AUTH_SESSION_REVOKED' })
  fireEvent.click(screen.getByRole('button', { name: '创建账号' }))
  await waitFor(() => expect(ended).toHaveBeenCalledOnce())
  expect(screen.getByLabelText('新账号初始密码')).toHaveValue('')
  window.removeEventListener('huahai-admin-session-ended', ended)
})
