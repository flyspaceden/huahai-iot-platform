// 保险公司详情头部的“摄像头照片”总开关：填原因才能提交、带版本和幂等键、版本冲突时提示并重新读取。
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { AdminRequestError } from '../api/http'
import InsurersPage from './InsurersPage'
import { BUILTIN_CATALOG, type Insurer } from './insurers.api'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const insurer: Insurer = {
  insurer_id: 'i1', name: '保险公司甲', status: 'ACTIVE', note: '', version: 1, member_count: 0, grant_count: 0, unit_count: 0,
  next_expiry: null, next_expiry_in_days: null, camera_enabled: false, camera_version: 0,
}
let insurers: Insurer[] = [insurer]

beforeEach(() => {
  insurers = [insurer]
  read.mockReset().mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: insurers }
    if (path === '/insurers/i1/grants') return { items: [] }
    if (path === '/insurers/i1/unit-matrix') return { groups: [] }
    throw new Error(`unexpected ${path}`)
  })
  mutate.mockReset()
})

it('开通要填原因，提交版本 0 和幂等键，成功后显示已开通', async () => {
  mutate.mockResolvedValue({ insurer_id: 'i1', enabled: true, version: 1, updated_at: '2026-12-20T10:00:00+08:00' })
  render(<InsurersPage />)
  expect(await screen.findByText('摄像头照片：未开通')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog', { name: '开通摄像头照片 · 保险公司甲' })
  fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('请填写原因。')
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '  合同含摄像头  ' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/camera-access', 'PUT', { enabled: true, expected_version: 0, reason: '合同含摄像头' }, { idempotencyKey: expect.any(String) })
  expect(await screen.findByText('摄像头照片：已开通')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '关闭' })).toBeInTheDocument()
  expect(screen.queryByRole('alertdialog')).toBeNull()
})

it('版本冲突：提示刚被别人改过，并重新读取', async () => {
  mutate.mockRejectedValue(new AdminRequestError('VERSION_CONFLICT', undefined, undefined, 409))
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '试用' } })
  insurers = [{ ...insurer, camera_enabled: true, camera_version: 1 }]
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(await screen.findByText(/刚被别人改过/)).toBeInTheDocument()
  expect(await screen.findByText('摄像头照片：已开通')).toBeInTheDocument()
})

it('结果不确定时再点一次沿用同一个幂等键', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_503', undefined, undefined, 503))
    .mockResolvedValue({ insurer_id: 'i1', enabled: true, version: 1, updated_at: null })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '试用' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果还不确定')
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(mutate.mock.calls[1][3].idempotencyKey).toBe(mutate.mock.calls[0][3].idempotencyKey)
})
