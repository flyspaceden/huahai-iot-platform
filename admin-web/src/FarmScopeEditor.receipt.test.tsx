import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmScopeEditor from './FarmScopeEditor'
import { FarmRequestError, type FarmClient } from './api/farm'

const unit = '10000000-0000-4000-8000-000000000001'
const directory = { stations: [{ station_id: 'base', name: '海湾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }], units: [{ unit_id: unit, station_id: 'base', group_id: 'group', name: '一号塘' }], warehouses: [] }
const periods = [{ unit_id: unit, valid_from: '2026-10-24T10:00:00Z', valid_until: '2026-10-24T11:00:00Z' }, { unit_id: unit, valid_from: '2026-10-25T00:00:00Z', valid_until: '2026-11-01T00:00:00Z' }]
const member = { membership_id: 'member', display_name: '王师傅', version: 7, scopes: periods }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
afterEach(() => vi.useRealTimers())

it('保存前授权到期仍完整提交原时段，用明确接受清单确认，不按客户端时钟删除历史', async () => {
  vi.useFakeTimers({ toFake: ['Date'] }); vi.setSystemTime(new Date('2026-10-24T10:59:00Z'))
  const request = vi.fn().mockResolvedValueOnce(directory).mockImplementationOnce(async (_path, _method, body) => ({ membership_id: 'member', version: 8, scopes: [periods[1]], applied_scopes: body.scopes })), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={member} onClose={vi.fn()} onSaved={saved} />)
  await screen.findByRole('checkbox', { name: '海湾基地' }); vi.setSystemTime(new Date('2026-10-24T11:01:00Z'))
  fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(request.mock.calls[1][2].scopes).toEqual(periods); expect(screen.queryByRole('button', { name: '用原操作重试' })).not.toBeInTheDocument()
})

it.each([null, [], [periods[1], periods[1]], [{ ...periods[0], unit_id: 'other' }, periods[1]], [{ ...periods[0], valid_until: '2026-10-24T11:30:00Z' }, periods[1]]])('明确接受清单不完整或不匹配时不回退到表面正常的scopes %j', async applied_scopes => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValue({ membership_id: 'member', version: 8, scopes: periods, applied_scopes }), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={member} onClose={vi.fn()} onSaved={saved} />)
  await screen.findByRole('checkbox', { name: '海湾基地' }); fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(request).toHaveBeenCalledTimes(3)); expect(saved).not.toHaveBeenCalled(); expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})

it('兼容旧正常scopes回执，日期按实际时刻比较，行顺序不影响确认', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockResolvedValueOnce({ membership_id: 'member', version: 8, scopes: [periods[1], { ...periods[0], valid_until: '2026-10-24T19:00:00+08:00' }] }), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={member} onClose={vi.fn()} onSaved={saved} />)
  await screen.findByRole('checkbox', { name: '海湾基地' }); fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
})

it('旧回执允许新增资源由服务端填写生效时刻，但不能把长期授权悄悄变为有限期', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockImplementationOnce(async (_path, _method, body) => ({ membership_id: 'member', version: 8, scopes: body.scopes.map((scope: Record<string, unknown>) => ({ ...scope, valid_from: '2026-10-24T11:00:00Z', valid_until: null })) })), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={{ ...member, scopes: [] }} onClose={vi.fn()} onSaved={saved} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '海湾基地' })); fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
})

it('长期授权的明确接受清单出现结束日期时保持原命令待核对', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockImplementationOnce(async (_path, _method, body) => ({ membership_id: 'member', version: 8, scopes: body.scopes, applied_scopes: body.scopes.map((scope: Record<string, unknown>) => ({ ...scope, valid_until: '2026-11-01T00:00:00Z' })) })), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={{ ...member, scopes: [] }} onClose={vi.fn()} onSaved={saved} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '海湾基地' })); fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); await screen.findByRole('button', { name: '用原操作重试' }); expect(saved).not.toHaveBeenCalled()
})

it('未知后版本冲突不同时禁死核对与关闭，仍只用原UUID和原版本获取回执', async () => {
  const request = vi.fn().mockResolvedValueOnce(directory).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '回执未取得')).mockRejectedValueOnce(new FarmRequestError('VERSION_CONFLICT', '新版已存在', 409)).mockImplementationOnce(async (_path, _method, body) => ({ membership_id: 'member', version: 8, scopes: [periods[1]], applied_scopes: body.scopes })), saved = vi.fn()
  render(<FarmScopeEditor client={clientFor(request)} company="company" member={member} onClose={vi.fn()} onSaved={saved} />)
  await screen.findByRole('checkbox', { name: '海湾基地' }); fireEvent.click(screen.getByRole('button', { name: '保存成员资源范围' })); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试' }))
  await screen.findByText('此记录已被更正。你的输入已保留，请重新读取服务器版本后核对。')
  expect(screen.getByRole('button', { name: '用原操作重试' })).toBeEnabled()
  expect(screen.getByRole('button', { name: '返回成员设置' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(saved).toHaveBeenCalledOnce())
  expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2]); expect(request.mock.calls[2][2]).toEqual(request.mock.calls[3][2])
})
