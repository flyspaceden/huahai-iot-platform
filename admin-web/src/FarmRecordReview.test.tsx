import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmRecordReview from './FarmRecordReview'
import { FarmRequestError, type FarmClient } from './api/farm'

const record = { record_id: 'record-a', revision: 3, review_status: 'PENDING' }
const receipt = { record_id: 'record-a', revision: 3, review_status: 'VERIFIED', review_id: 'review-a' }
const clientFor = (request = vi.fn().mockResolvedValue(receipt)) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const choose = (value = 'VERIFIED') => fireEvent.change(screen.getByLabelText('复核结论'), { target: { value } })
const submit = () => fireEvent.click(screen.getByRole('button', { name: '提交事后复核' }))

it('在记录详情直接选结论并提交原版本，无需另外开弹窗或填写内部编号', async () => {
  const client = clientFor(), saved = vi.fn(); render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed onSaved={saved} />)
  expect(client.request).not.toHaveBeenCalled(); choose(); fireEvent.change(screen.getByLabelText('复核备注'), { target: { value: '数量已核对' } }); submit()
  await screen.findByText('已复核无误。')
  expect(client.request).toHaveBeenCalledWith('/organizations/A/records/record-a/reviews', 'POST', { client_command_id: expect.any(String), revision: 3, decision: 'VERIFIED', note: '数量已核对' })
  expect(screen.queryByRole('heading')).not.toBeInTheDocument(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument(); expect(screen.getByRole('button', { name: '提交事后复核' })).toBeDisabled(); expect(saved).toHaveBeenCalledOnce()
})

it('需更正只写复核结论，不自动撤销、修改事实或再次入账', async () => {
  const client = clientFor(vi.fn().mockResolvedValue({ ...receipt, review_status: 'NEEDS_CORRECTION' })); render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed />)
  choose('NEEDS_CORRECTION'); submit(); await screen.findByText('已标记需更正，原记录仍保留。')
  expect(client.request).toHaveBeenCalledTimes(1); expect(vi.mocked(client.request).mock.calls[0][2]).toMatchObject({ decision: 'NEEDS_CORRECTION', revision: 3 })
})

it.each([['无复核权限', false, 'PENDING'], ['本人免复核', true, 'EXEMPT'], ['已经复核', true, 'VERIFIED']])('%s不显示复核操作也不访问接口', (_, allowed, review_status) => {
  const client = clientFor(); render(<FarmRecordReview userId="actor-a" client={client} company="A" record={{ ...record, review_status }} allowed={Boolean(allowed)} />)
  expect(screen.queryByRole('button')).not.toBeInTheDocument(); expect(client.request).not.toHaveBeenCalled()
})

it.each(['NETWORK_UNAVAILABLE', 'HTTP_200'])('%s未知回执锁住结论与备注、父级详情关闭，重试携带原命令和原版本', async code => {
  const request = vi.fn().mockRejectedValueOnce(new FarmRequestError(code, '回执未取得', code === 'HTTP_200' ? 200 : 0)).mockResolvedValueOnce(receipt), pending = vi.fn()
  render(<FarmRecordReview userId="actor-a" client={clientFor(request)} company="A" record={record} allowed onPendingChange={pending} />)
  choose(); submit(); const retry = await screen.findByRole('button', { name: '用原操作重试复核' })
  expect(screen.getByLabelText('复核结论')).toBeDisabled(); expect(screen.getByLabelText('复核备注')).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(retry); await screen.findByText('已复核无误。')
  expect(request.mock.calls[0][2]).toEqual(request.mock.calls[1][2])
  await waitFor(() => expect(pending).toHaveBeenLastCalledWith(false))
})

it('原记录已经更正时不以旧版本复核，重新读取后由新版本重新选择', async () => {
  const request = vi.fn().mockRejectedValue(new FarmRequestError('VERSION_CONFLICT', '版本变化', 409)), refresh = vi.fn(), client = clientFor(request)
  const view = render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed onRefresh={refresh} />)
  choose(); submit(); const reread = await screen.findByRole('button', { name: '重新读取记录' })
  expect(screen.getByRole('button', { name: '提交事后复核' })).toBeDisabled(); fireEvent.click(reread); expect(refresh).toHaveBeenCalledOnce()
  view.rerender(<FarmRecordReview userId="actor-a" client={client} company="A" record={{ ...record, revision: 4 }} allowed />)
  expect(screen.getByLabelText('复核结论')).toHaveValue(''); expect(screen.getByRole('button', { name: '提交事后复核' })).toBeEnabled(); expect(request).toHaveBeenCalledTimes(1)
})

it.each([{ ...receipt, record_id: 'other' }, { ...receipt, revision: 2 }, { ...receipt, review_status: 'NEEDS_CORRECTION' }, { ...receipt, review_id: '' }])('不能把不匹配回执当复核成功%j', async response => {
  const saved = vi.fn(); render(<FarmRecordReview userId="actor-a" client={clientFor(vi.fn().mockResolvedValue(response))} company="A" record={record} allowed onSaved={saved} />)
  choose(); submit(); await screen.findByRole('button', { name: '用原操作重试复核' }); expect(saved).not.toHaveBeenCalled()
})

it('公司切换后丢弃旧详情回执，不把旧公司复核结果显示到新公司', async () => {
  let resolve!: (value: unknown) => void
  const request = vi.fn().mockImplementation(() => new Promise(value => { resolve = value })), saved = vi.fn(), client = clientFor(request)
  const view = render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed onSaved={saved} />)
  choose(); submit(); await waitFor(() => expect(request).toHaveBeenCalledOnce())
  view.rerender(<FarmRecordReview userId="actor-a" client={client} company="B" record={record} allowed onSaved={saved} />)
  await act(async () => resolve(receipt)); expect(saved).not.toHaveBeenCalled(); expect(screen.queryByText('已复核无误。')).not.toBeInTheDocument(); expect(screen.getByLabelText('复核结论')).toHaveValue('')
})

it('选择结论即锁住详情关闭，失权仍保留只读内容，可明确清空解除草稿锁', () => {
  const client = clientFor(), pending = vi.fn(), view = render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed onPendingChange={pending} />)
  choose(); expect(pending).toHaveBeenLastCalledWith(true)
  view.rerender(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed={false} onPendingChange={pending} />)
  expect(screen.getByLabelText('复核结论')).toHaveValue('VERIFIED'); expect(screen.getByLabelText('复核结论')).toBeDisabled(); expect(screen.getByRole('button', { name: '提交事后复核' })).toBeDisabled(); expect(screen.getByRole('button', { name: '重新读取复核权限' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '清空复核内容' })); expect(pending).toHaveBeenLastCalledWith(false); expect(client.request).not.toHaveBeenCalled()
})

it.each([false, true])('未知复核保留原命令，指定负责人或最高身份恢复后重试（最高=%s）', async highest => {
  let attempts = 0, actor = 'actor-b', isReviewer = true, isHighest = false
  const request = vi.fn().mockImplementation(async (path: string, _method?: string, _body?: unknown) => {
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'A' }, member: { user_id: actor, permissions: ['records.review'], is_reviewer: isReviewer, is_company_permission_owner: isHighest } }
    if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线')
    if (attempts === 2) throw new FarmRequestError('HTTP_403', '权限已撤销', 403)
    return receipt
  })
  render(<FarmRecordReview userId="actor-a" client={clientFor(request)} company="A" record={record} allowed />); choose(); submit(); fireEvent.click(await screen.findByRole('button', { name: '用原操作重试复核' })); await screen.findByRole('button', { name: '重新读取复核权限' })
  expect(screen.getByRole('button', { name: '清空复核内容' })).toBeDisabled(); fireEvent.click(screen.getByRole('button', { name: '重新读取复核权限' })); await screen.findByText('登录身份已变化，请恢复原账号后核对本次复核。')
  actor = 'actor-a'; isReviewer = false; fireEvent.click(screen.getByRole('button', { name: '重新读取复核权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '重新读取复核权限' })).toBeEnabled()); expect(screen.getByRole('button', { name: '用原操作重试复核' })).toBeDisabled()
  isReviewer = !highest; isHighest = highest; fireEvent.click(screen.getByRole('button', { name: '重新读取复核权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '用原操作重试复核' })).toBeEnabled()); fireEvent.click(screen.getByRole('button', { name: '用原操作重试复核' })); await screen.findByText('已复核无误。')
  const writes = request.mock.calls.filter(([path]) => path.endsWith('/reviews')); expect(writes).toHaveLength(3); expect(writes[0][2]).toEqual(writes[1][2]); expect(writes[0][2]).toEqual(writes[2][2])
})

it('提交期间权限变化的回执保留为待核对，不触发成功或允许另写', async () => {
  let finish!: (value: unknown) => void
  const request = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), saved = vi.fn(), client = clientFor(request), view = render(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed onSaved={saved} />)
  choose(); submit(); view.rerender(<FarmRecordReview userId="actor-a" client={client} company="A" record={record} allowed={false} onSaved={saved} />); await act(async () => finish(receipt))
  expect(saved).not.toHaveBeenCalled(); expect(screen.getByLabelText('复核结论')).toHaveValue('VERIFIED'); expect(screen.getByRole('button', { name: '用原操作重试复核' })).toBeDisabled(); expect(screen.getByRole('button', { name: '重新读取复核权限' })).toBeEnabled()
})

it('明确403拒绝后恢复权限，主动编辑结论时生成新命令并提交修改后的内容', async () => {
  let attempts = 0
  const request = vi.fn().mockImplementation(async (path: string, _method?: string, body?: Record<string, unknown>) => {
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'A' }, member: { user_id: 'actor-a', permissions: ['records.review'], is_reviewer: true } }
    if (++attempts === 1) throw new FarmRequestError('SCOPE_FORBIDDEN', '权限不足', 403)
    return { ...receipt, review_status: body?.decision }
  })
  render(<FarmRecordReview userId="actor-a" client={clientFor(request)} company="A" record={record} allowed />); choose(); submit(); fireEvent.click(await screen.findByRole('button', { name: '重新读取复核权限' })); await waitFor(() => expect(screen.getByLabelText('复核结论')).toBeEnabled())
  choose('NEEDS_CORRECTION'); fireEvent.change(screen.getByLabelText('复核备注'), { target: { value: '恢复后重新核对' } }); submit(); await screen.findByText('已标记需更正，原记录仍保留。')
  const writes = request.mock.calls.filter(([path]) => path.endsWith('/reviews')); expect(writes[1][2]).toMatchObject({ decision: 'NEEDS_CORRECTION', note: '恢复后重新核对', revision: 3 }); expect(writes[1][2]?.client_command_id).not.toBe(writes[0][2]?.client_command_id)
})
