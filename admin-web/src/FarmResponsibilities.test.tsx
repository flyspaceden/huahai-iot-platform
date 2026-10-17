import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmResponsibilities from './FarmResponsibilities'
import { FarmRequestError, type FarmClient } from './api/farm'

const directory = { units: [{ unit_id: 'pond-a', station_id: 'base', group_id: 'group', name: '一号塘', unit_type: 'POND', status: 'ACTIVE' }, { unit_id: 'pond-b', station_id: 'base', group_id: 'group', name: '二号塘', unit_type: 'POND', status: 'ACTIVE' }], members: [{ membership_id: 'member-a', user_id: 'a', display_name: '王师傅' }, { membership_id: 'member-b', user_id: 'b', display_name: '李师傅' }] }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const assignment = { membership_id: 'member-a', version: 3, unit_ids: ['pond-a'] }

it('空保存回执锁定原操作重试，不允许另起分配命令', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce(assignment).mockResolvedValueOnce(null).mockResolvedValueOnce({ ...assignment, version: 4 })
  render(<FarmResponsibilities client={clientFor(request)} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  await screen.findByRole('checkbox', { name: '一号塘' })
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试分配' })
  expect(screen.getByRole('checkbox', { name: '二号塘' })).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('负责单元已保存。')).toBeVisible()
  expect(request.mock.calls[2][2]).toEqual(request.mock.calls[3][2])
})

it('单独保存负责清单与独立版本，不调用或改写权限和资源范围', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce(assignment).mockResolvedValueOnce({ ...assignment, version: 4, unit_ids: ['pond-a', 'pond-b'] })
  render(<FarmResponsibilities client={clientFor(request)} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  fireEvent.click(await screen.findByRole('checkbox', { name: '二号塘' }))
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  expect(await screen.findByText('负责单元已保存。')).toBeVisible()
  expect(request.mock.calls[2]).toEqual(['/organizations/A/members/member-a/responsibilities', 'PUT', { client_command_id: expect.any(String), expected_version: 3, unit_ids: ['pond-a', 'pond-b'] }])
  expect(request.mock.calls.every(call => !/scopes|permissions/.test(call[0]))).toBe(true)
})
it('无授权不读取成员目录；切换成员丢弃旧分配回包', async () => {
  let finish!: (value: typeof assignment) => void
  const request = vi.fn().mockResolvedValueOnce(directory).mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ membership_id: 'member-b', version: 0, unit_ids: ['pond-b'] }), client = clientFor(request)
  const page = render(<FarmResponsibilities client={client} company="A" allowed={false} />)
  expect(request).not.toHaveBeenCalled()
  page.rerender(<FarmResponsibilities client={client} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  fireEvent.change(screen.getByLabelText('负责单元的公司成员'), { target: { value: 'member-b' } })
  expect(await screen.findByRole('checkbox', { name: '二号塘' })).toBeChecked()
  await act(async () => finish(assignment))
  expect(screen.getByRole('checkbox', { name: '一号塘' })).not.toBeChecked()
  expect(screen.getByRole('checkbox', { name: '二号塘' })).toBeChecked()
})
it('不确定结果锁定分配，同一命令重试，不重复扩大清单', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce(assignment).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断')).mockResolvedValueOnce({ ...assignment, version: 4 })
  render(<FarmResponsibilities client={clientFor(request)} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  await screen.findByRole('checkbox', { name: '一号塘' })
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试分配' })
  expect(screen.getByRole('checkbox', { name: '二号塘' })).toBeDisabled()
  expect(screen.getByLabelText('负责单元的公司成员')).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('负责单元已保存。')).toBeVisible()
  expect(request.mock.calls[2][2]).toEqual(request.mock.calls[3][2])
})
it('换公司后旧成员清单与旧写入回包均不展示', async () => {
  let finish!: (value: typeof assignment) => void
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce(assignment).mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ units: [], members: [{ membership_id: 'member-c', user_id: 'c', display_name: 'B公司员工' }] }), client = clientFor(request)
  const page = render(<FarmResponsibilities client={client} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  await screen.findByRole('checkbox', { name: '一号塘' })
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  page.rerender(<FarmResponsibilities client={client} company="B" allowed />)
  await screen.findByRole('option', { name: 'B公司员工' })
  await act(async () => finish({ ...assignment, version: 4 }))
  expect(screen.queryByRole('option', { name: '王师傅' })).not.toBeInTheDocument()
  expect(screen.queryByText('负责单元已保存。')).not.toBeInTheDocument()
  expect(screen.queryByRole('checkbox', { name: '一号塘' })).not.toBeInTheDocument()
})
it('版本冲突保留选择，重新读取后才能保存', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce(assignment).mockRejectedValueOnce(new FarmRequestError('VERSION_CONFLICT', '版本冲突')).mockResolvedValueOnce({ ...assignment, version: 8, unit_ids: [] })
  render(<FarmResponsibilities client={clientFor(request)} company="A" allowed />)
  fireEvent.change(await screen.findByLabelText('负责单元的公司成员'), { target: { value: 'member-a' } })
  fireEvent.click(await screen.findByRole('checkbox', { name: '二号塘' }))
  fireEvent.click(screen.getByRole('button', { name: '保存负责单元' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('你的输入已保留')
  expect(screen.getByRole('checkbox', { name: '二号塘' })).toBeChecked()
  expect(screen.getByRole('button', { name: '保存负责单元' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取分配' }))
  await waitFor(() => expect(screen.getByRole('checkbox', { name: '一号塘' })).not.toBeChecked())
  expect(screen.getByRole('button', { name: '保存负责单元' })).toBeEnabled()
})
