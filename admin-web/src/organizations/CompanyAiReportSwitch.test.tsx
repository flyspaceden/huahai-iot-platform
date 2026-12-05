// 公司行的 AI 分析报告开通开关：只给平台超级管理员、填原因、关闭提示、版本冲突时提示并重新读取。
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { AdminRequestError } from '../api/http'
import CompanyAiReportSwitch, { useAiReportAccess } from './CompanyAiReportSwitch'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

function Row({ roles, id = 'o1', name = '示例水产公司' }: { roles: string[]; id?: string; name?: string }) {
  const access = useAiReportAccess(roles)
  return <div role="row" aria-label={name}><CompanyAiReportSwitch roles={roles} organizationId={id} name={name} access={access} /></div>
}
const renderSwitch = ({ roles }: { roles: string[] }) => render(<Row roles={roles} />)

beforeEach(() => {
  read.mockReset().mockResolvedValue({ items: [] })
  mutate.mockReset()
})

it('只有平台超级管理员能看到公司开通开关', async () => {
  const { unmount } = renderSwitch({ roles: ['COMPANY_SUPER_ADMIN'] })
  expect(screen.queryByText(/AI 分析报告/)).toBeNull()
  expect(read).not.toHaveBeenCalled()
  unmount()
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  expect(await screen.findByText('AI 分析报告：未开通')).toBeInTheDocument()
  expect(read).toHaveBeenCalledWith('/organizations/ai-report-access')
})

it('开通要填原因，没有记录的公司版本按 0 提交', async () => {
  mutate.mockResolvedValue({ organization_id: 'o1', enabled: true, version: 1, updated_at: '2026-12-05T10:00:00+08:00' })
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog', { name: '开通 AI 分析报告 · 示例水产公司' })
  expect(within(dialog).queryByText('关闭后这家公司的人看不到任何一期报告。')).toBeNull()
  fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('请填写原因。')
  expect(mutate).not.toHaveBeenCalled()
  expect(within(dialog).getByRole('textbox', { name: /原因/ })).toHaveAttribute('maxlength', '200')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '  合同已签  ' } })
  read.mockResolvedValue({ items: [{ organization_id: 'o1', enabled: true, version: 1, updated_at: '2026-12-05T10:00:00+08:00' }] })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(mutate).toHaveBeenCalledWith('/organizations/o1/ai-report-access', 'PUT', { enabled: true, expected_version: 0, reason: '合同已签' }, { idempotencyKey: expect.any(String) })
  expect(await screen.findByText('AI 分析报告：已开通')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '关闭' })).toBeInTheDocument()
  expect(screen.queryByRole('alertdialog')).toBeNull()
})

it('关闭时提示看不到任何一期报告，带当前版本', async () => {
  read.mockResolvedValue({ items: [{ organization_id: 'o1', enabled: true, version: 4, updated_at: null }] })
  mutate.mockResolvedValue({ organization_id: 'o1', enabled: false, version: 5, updated_at: null })
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  expect(await screen.findByText('AI 分析报告：已开通')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  const dialog = await screen.findByRole('alertdialog', { name: '关闭 AI 分析报告 · 示例水产公司' })
  expect(within(dialog).getByText('关闭后这家公司的人看不到任何一期报告。')).toBeVisible()
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '合同到期' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认关闭' })) })
  expect(mutate).toHaveBeenCalledWith('/organizations/o1/ai-report-access', 'PUT', { enabled: false, expected_version: 4, reason: '合同到期' }, { idempotencyKey: expect.any(String) })
})

it('状态刚被别人改过：关掉弹窗、提示一句并重新读取', async () => {
  mutate.mockRejectedValue(new AdminRequestError('VERSION_CONFLICT', undefined, '内容已被别人修改，请刷新后再试', 409))
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '试用' } })
  read.mockResolvedValue({ items: [{ organization_id: 'o1', enabled: true, version: 1, updated_at: null }] })
  const reads = read.mock.calls.length
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(await screen.findByRole('status')).toHaveTextContent('这家公司的开通状态刚被别人改过')
  expect(read.mock.calls.length).toBeGreaterThan(reads)
  expect(await screen.findByText('AI 分析报告：已开通')).toBeInTheDocument()
})

it('已经是这个状态：同样提示并重新读取，不出现错误码', async () => {
  mutate.mockRejectedValue(new AdminRequestError('SETTING_UNCHANGED', undefined, undefined, 409))
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '试用' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  const status = await screen.findByRole('status')
  expect(status).toHaveTextContent('已经是这个状态了')
  expect(status.textContent).not.toMatch(/[A-Z_]{4,}/)
})

it('结果不确定时再点一次沿用同一个编号', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_503', undefined, undefined, 503)).mockResolvedValue({ organization_id: 'o1', enabled: true, version: 1, updated_at: null })
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  fireEvent.click(await screen.findByRole('button', { name: '开通' }))
  const dialog = await screen.findByRole('alertdialog')
  fireEvent.change(within(dialog).getByRole('textbox', { name: /原因/ }), { target: { value: '试用' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('结果还不确定')
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认开通' })) })
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(mutate.mock.calls[1][3].idempotencyKey).toBe(mutate.mock.calls[0][3].idempotencyKey)
})

it('第一次没读到时可以重新读取', async () => {
  read.mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_503', undefined, undefined, 503))
  renderSwitch({ roles: ['PLATFORM_SUPER_ADMIN'] })
  expect(await screen.findByText(/AI 分析报告：没读到/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取' }))
  expect(await screen.findByText('AI 分析报告：未开通')).toBeInTheDocument()
})
