import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmScopeEditor from './FarmScopeEditor'
import { FarmClient, FarmRequestError } from './api/farm'

const directory = { stations: [{ station_id: 'base', name: '青山基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '东区管理组' }], units: [{ unit_id: 'pond', group_id: 'group', station_id: 'base', name: '一号塘', unit_type: 'POND' }], warehouses: [{ warehouse_id: 'store', station_id: 'base', name: '饲料仓' }] }
const member = { membership_id: 'member', version: 7, display_name: '王师傅', scope_mode: 'SCOPED', scopes: [{ scope_id: 'old', unit_id: 'pond', granted_by: 'author', valid_until: '2027-01-01T00:00:00Z' }] }

it('按名称选上级和仓库，完整提交原到期时间及成员版本，既有审计字段不回传', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce({ version: 8 })
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  const onSaved = vi.fn()
  render(<FarmScopeEditor client={client} company="company" member={member} onClose={vi.fn()} onSaved={onSaved} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '青山基地' }))
  fireEvent.click(screen.getByRole('checkbox', { name: /饲料仓.*由已选基地继承/ }))
  fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' }))
  await waitFor(() => expect(onSaved).toHaveBeenCalled())
  expect(request.mock.calls[1]).toEqual(['/organizations/company/members/member/scopes', 'PUT', { client_command_id: expect.any(String), expected_version: 7, scopes: [{ unit_id: 'pond', valid_until: member.scopes[0].valid_until }, { station_id: 'base' }, { warehouse_id: 'store' }] }])
})

it('结果不确定时锁定范围并以相同命令和清单重试', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '连接已中断')).mockResolvedValueOnce({ version: 8 })
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  render(<FarmScopeEditor client={client} company="company" member={member} onClose={vi.fn()} onSaved={vi.fn()} />)
  await screen.findByRole('checkbox', { name: '青山基地' })
  fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3))
  expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
  expect(screen.getByRole('checkbox', { name: '青山基地' })).toBeDisabled()
})
it('公司总仓可选，同资源多个计划授权时段完整保留', async () => {
  const periods = [{ unit_id: 'pond', valid_from: '2026-11-01T00:00:00Z', valid_until: '2026-12-01T00:00:00Z' }, { unit_id: 'pond', valid_from: '2027-01-01T00:00:00Z', valid_until: '2027-02-01T00:00:00Z' }]
  const request = vi.fn().mockResolvedValueOnce({ ...directory, warehouses: [...directory.warehouses, { warehouse_id: 'company-store', station_id: null, name: '公司饲料总仓' }] }).mockResolvedValueOnce({ version: 8 })
  const client = { request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` } as unknown as FarmClient
  render(<FarmScopeEditor client={client} company="company" member={{ ...member, scopes: periods }} onClose={vi.fn()} onSaved={vi.fn()} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '公司饲料总仓' }))
  fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(2))
  expect(request.mock.calls[1][2]).toMatchObject({ expected_version: 7, scopes: [...periods, { warehouse_id: 'company-store' }] })
})
