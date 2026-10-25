import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmCompanySettings from './FarmCompanySettings'
import { FarmRequestError, type FarmClient } from './api/farm'

const page = <T,>(items: T[], next_cursor: string | null = null) => ({ items, has_more: Boolean(next_cursor), next_cursor })
const member = (user_id: string, display_name: string, status = 'ACTIVE') => ({ user_id, display_name, status })
const directory = { organization_id: 'A', version: 7, public_join_enabled: false, public_summary: '原公司简介' }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const publicSwitch = () => screen.getByRole('checkbox', { name: '公开公司并接受加入申请' })

it('无管理权限不读取任何设置，单独目录权限不读取成员或负责人', async () => {
  const request = vi.fn().mockResolvedValue(directory), client = clientFor(request)
  const view = render(<FarmCompanySettings client={client} company="A" canManageReviewers={false} canManageDirectory={false} />)
  expect(request).not.toHaveBeenCalled()
  view.rerender(<FarmCompanySettings client={client} company="A" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  expect(request.mock.calls.every(([path]) => path === '/organizations/A/directory-settings')).toBe(true)
  expect(screen.queryByRole('heading')).not.toBeInTheDocument()
})

it('完整读取分页成员，以名字选负责人并保留目录未知及离开成员，明确取消后才保存', async () => {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: { user_ids: string[] }) => {
    if (method === 'PUT') return { user_ids: body!.user_ids }
    if (path.endsWith('/reviewers')) return page([{ user_id: 'a' }, { user_id: 'c' }, { user_id: 'missing' }])
    if (path.endsWith('cursor=next')) return page([member('b', '李四'), member('c', '王五', 'LEFT')])
    if (path.includes('/members?')) return page([member('a', '张三')], 'next')
    throw new Error(path)
  })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers canManageDirectory={false} />)
  expect(await screen.findByRole('checkbox', { name: '张三' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: '王五（已停用，原负责人）' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: '原负责人1（成员目录未找到）' })).toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('明确取消')
  expect(request.mock.calls.some(([, method]) => method === 'PUT')).toBe(false)
  fireEvent.click(screen.getByRole('checkbox', { name: '王五（已停用，原负责人）' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '原负责人1（成员目录未找到）' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '李四' }))
  fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' }))
  expect(await screen.findByText('复核负责人已保存。')).toBeVisible()
  expect(request.mock.calls.find(([, method]) => method === 'PUT')?.[2]).toEqual({ client_command_id: expect.any(String), user_ids: ['a', 'b'] })
  expect(request.mock.calls.some(([path]) => /directory-settings/.test(path))).toBe(false)
})

it('负责人保存网络不确定时锁定名单，重试使用原命令且不重读覆盖', async () => {
  let attempts = 0
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: { user_ids: string[] }) => {
    if (method === 'PUT') { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断'); return { user_ids: body!.user_ids } }
    return path.endsWith('/reviewers') ? page([{ user_id: 'a' }]) : page([member('a', '张三'), member('b', '李四')])
  })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers canManageDirectory={false} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '李四' }))
  fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试负责人设置' })
  expect(screen.getByRole('checkbox', { name: '张三' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新读取负责人' })).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('复核负责人已保存。')).toBeVisible()
  const writes = request.mock.calls.filter(([, method]) => method === 'PUT')
  expect(writes[0][2]).toEqual(writes[1][2])
})

it('公开设置自动携带读取版本，用户只设置公开状态和简介', async () => {
  const saved = vi.fn(), request = vi.fn().mockImplementation(async (_: string, method = 'GET', body?: Record<string, unknown>) => method === 'PATCH' ? { ...directory, ...body, version: 8 } : directory)
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers={false} canManageDirectory onSaved={saved} />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  fireEvent.click(publicSwitch())
  fireEvent.change(screen.getByLabelText('公司公开简介'), { target: { value: '种养结合基地' } })
  fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  expect(await screen.findByText('公开申请设置已保存。')).toBeVisible()
  expect(request.mock.calls.find(([, method]) => method === 'PATCH')?.[2]).toEqual({ client_command_id: expect.any(String), expected_version: 7, public_join_enabled: true, public_summary: '种养结合基地' })
  expect(saved).toHaveBeenCalledOnce()
  expect(screen.queryByLabelText(/版本/)).not.toBeInTheDocument()
})

it('目录版本冲突保留输入，重读只保留真正改过的字段并使用新版本', async () => {
  let writes = 0, reads = 0
  const request = vi.fn().mockImplementation(async (_: string, method = 'GET', body?: Record<string, unknown>) => {
    if (method === 'PATCH') { if (++writes === 1) throw new FarmRequestError('VERSION_CONFLICT', '冲突', 409); return { ...directory, ...body, version: 10 } }
    return ++reads === 1 ? directory : { ...directory, version: 9, public_summary: '其他负责人更新的简介' }
  })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  fireEvent.click(publicSwitch()); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('输入已保留')
  expect(publicSwitch()).toBeChecked()
  expect(screen.getByRole('button', { name: '保存公开申请设置' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取公开设置' }))
  await waitFor(() => expect(screen.getByLabelText('公司公开简介')).toHaveValue('其他负责人更新的简介'))
  expect(publicSwitch()).toBeChecked()
  fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  expect(await screen.findByText('公开申请设置已保存。')).toBeVisible()
  expect(request.mock.calls.filter(([, method]) => method === 'PATCH')[1][2]).toMatchObject({ expected_version: 9, public_join_enabled: true, public_summary: '其他负责人更新的简介' })
})

it('目录保存回执缺失锁定原操作重试，不重复修改版本', async () => {
  let writes = 0
  const request = vi.fn().mockImplementation(async (_: string, method = 'GET', body?: Record<string, unknown>) => method === 'PATCH' ? ++writes === 1 ? null : { ...directory, ...body, version: 8 } : directory)
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  fireEvent.click(publicSwitch()); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试公开设置' })
  expect(publicSwitch()).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新读取公开设置' })).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('公开申请设置已保存。')).toBeVisible()
  const bodies = request.mock.calls.filter(([, method]) => method === 'PATCH').map(([, , body]) => body)
  expect(bodies[0]).toEqual(bodies[1])
})

it('切换公司后不显示旧公司迟到的读写回执，撤销操作权限立即卸载表单', async () => {
  let finish!: (value: unknown) => void
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'PATCH') return new Promise(resolve => { finish = resolve })
    return { ...directory, organization_id: path.includes('/B/') ? 'B' : 'A', public_summary: path.includes('/B/') ? '乙公司' : '甲公司' }
  }), client = clientFor(request)
  const view = render(<FarmCompanySettings client={client} company="A" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  fireEvent.click(publicSwitch()); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  view.rerender(<FarmCompanySettings client={client} company="B" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(screen.getByLabelText('公司公开简介')).toHaveValue('乙公司'))
  await act(async () => finish({ ...directory, version: 8, public_join_enabled: true }))
  expect(screen.getByLabelText('公司公开简介')).toHaveValue('乙公司')
  expect(screen.queryByText('公开申请设置已保存。')).not.toBeInTheDocument()
  view.rerender(<FarmCompanySettings client={client} company="B" canManageReviewers={false} canManageDirectory={false} />)
  expect(screen.queryByLabelText('公司公开简介')).not.toBeInTheDocument()
})

it('成员分页不完整不能保存负责人', async () => {
  const request = vi.fn().mockImplementation(async (path: string) => path.endsWith('/reviewers') ? page([{ user_id: 'missing' }]) : { ...page([member('a', '张三')]), has_more: true })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers canManageDirectory={false} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('分页未完成')
  expect(screen.getByRole('button', { name: '保存复核负责人' })).toBeDisabled()
  expect(request.mock.calls.some(([, method]) => method === 'PUT')).toBe(false)
})

it('保存时权限已撤销，清除设置副本并停止后续提交和重读', async () => {
  const request = vi.fn().mockImplementation(async (_: string, method = 'GET') => {
    if (method === 'PATCH') throw new FarmRequestError('SCOPE_FORBIDDEN', '权限已撤销', 403)
    return directory
  })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers={false} canManageDirectory />)
  await waitFor(() => expect(publicSwitch()).toBeEnabled())
  fireEvent.click(publicSwitch()); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('操作权限')
  expect(screen.getByLabelText('公司公开简介')).toHaveValue('')
  expect(screen.getByRole('button', { name: '保存公开申请设置' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新读取公开设置' })).toBeDisabled()
  expect(request.mock.calls.filter(([, method]) => method === 'PATCH')).toHaveLength(1)
})

it('向父级聚合两域待确认状态，任一保存未结束就阻止导航，卸载时释放', async () => {
  let completeReviewers!: (value: unknown) => void, completeDirectory!: (value: unknown) => void
  const pending = vi.fn(), request = vi.fn().mockImplementation(async (path: string, method = 'GET') => {
    if (method === 'PUT') return new Promise(resolve => { completeReviewers = resolve })
    if (method === 'PATCH') return new Promise(resolve => { completeDirectory = resolve })
    if (path.endsWith('/directory-settings')) return directory
    return path.endsWith('/reviewers') ? page([{ user_id: 'a' }]) : page([member('a', '张三')])
  })
  const view = render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers canManageDirectory onPendingChange={pending} />)
  await screen.findByRole('checkbox', { name: '张三' }); await waitFor(() => expect(publicSwitch()).toBeEnabled())
  expect(pending).toHaveBeenLastCalledWith(false)
  fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' }))
  await waitFor(() => expect(pending).toHaveBeenLastCalledWith(true))
  fireEvent.click(publicSwitch()); fireEvent.click(screen.getByRole('button', { name: '保存公开申请设置' }))
  await act(async () => completeReviewers({ user_ids: ['a'] }))
  expect(pending).toHaveBeenLastCalledWith(true)
  await act(async () => completeDirectory(null))
  await screen.findByRole('button', { name: '用原操作重试公开设置' })
  expect(pending).toHaveBeenLastCalledWith(true)
  view.unmount()
  expect(pending).toHaveBeenLastCalledWith(false)
})

it('负责人原命令重试成功后通知父级可以恢复导航', async () => {
  let attempts = 0
  const pending = vi.fn(), request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: { user_ids: string[] }) => {
    if (method === 'PUT') { if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '连接中断'); return { user_ids: body!.user_ids } }
    return path.endsWith('/reviewers') ? page([{ user_id: 'a' }]) : page([member('a', '张三')])
  })
  render(<FarmCompanySettings client={clientFor(request)} company="A" canManageReviewers canManageDirectory={false} onPendingChange={pending} />)
  await screen.findByRole('checkbox', { name: '张三' })
  fireEvent.click(screen.getByRole('button', { name: '保存复核负责人' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试负责人设置' }))
  await screen.findByText('复核负责人已保存。')
  await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false))
})
