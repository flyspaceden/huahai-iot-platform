import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AuditPage, HealthPage, RecoveryPage, auditActorName } from './SystemPages'
import { auditActionName } from './auditActions'
import { forgetLists } from '../design/useListView'
import type { AdminSnapshot } from '../types'

const { read, readPage } = vi.hoisted(() => ({ read: vi.fn(), readPage: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, readPage } }))
beforeEach(() => { read.mockReset(); readPage.mockReset(); forgetLists() })

const health: AdminSnapshot['systemHealth'] = Array.from({ length: 23 }, (_, i) => ({ component: `组件${i}`, status: i % 2 ? '离线' : '正常', checkedAt: `2026-11-18 0${i % 10}:00`, evidence: `探测返回 ${200 + i}`, source: 'DEVICE' }))

describe('系统健康', () => {
  it('组件全部列出，不摆搜索和翻页', () => {
    render(<HealthPage health={health} />)
    expect(screen.getByRole('heading', { name: '系统健康' })).toBeInTheDocument()
    const table = screen.getByRole('table', { name: '系统健康' })
    expect(within(table).getAllByRole('row')).toHaveLength(24)
    expect(within(table).getAllByText('离线').length).toBeGreaterThan(0)
    expect(screen.queryByRole('searchbox')).not.toBeInTheDocument()
    expect(screen.queryByRole('navigation')).not.toBeInTheDocument()
  })

  it('没有记录时显示空状态', () => {
    render(<HealthPage health={[]} />)
    expect(screen.getByText('当前范围暂无记录。')).toBeInTheDocument()
  })
})

describe('系统审计', () => {
  const actor = '7f3c2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6'
  const user = (id: string, name: string, login: string) => ({ id, name, login, role: '', session: '', source: 'ADMIN_MANAGED' as const })
  const event = (id: string, more: object = {}) => ({ event_id: id, occurred_at: '2026-11-20T02:57:59.141244+08:00', action: 'auth.login', actor_hint: actor, target_hint: '后台', result: 'SUCCESS', reason_code: '', source_type: 'ADMIN_MANAGED', ...more })
  const asked = () => new URL(readPage.mock.calls.at(-1)![0], 'http://local').searchParams

  it('操作和结果写中文，时间为短格式（完整时间在 title），操作人显示姓名与账号而不是编号', async () => {
    readPage.mockResolvedValue({ data: [event('a2', { result: 'DENIED' }), event('a3', { actor_hint: '0e1d2c3b-4a59-4687-9a0b-1c2d3e4f5a6b', action: 'custom.action' })], nextCursor: null, total: 2 })
    render(<AuditPage audit={[]} users={[user(actor, '示例成员甲', 'member_a')]} />)
    expect(screen.getByRole('heading', { name: '系统审计' })).toBeInTheDocument()
    const [, first, second] = within(await screen.findByRole('table', { name: '系统审计' })).getAllByRole('row')
    expect(within(first).getByTitle('2026-11-20T02:57:59.141244+08:00').textContent).toMatch(/^(2026-)?11-20 02:57:59$/)
    for (const text of ['密码登录', '示例成员甲（member_a）', '后台', '拒绝']) expect(within(first).getByText(text)).toBeInTheDocument()
    expect(within(first).queryByText(/7f3c2a10/)).not.toBeInTheDocument()
    // 账号列表里找不到：不显示截断编号，完整编号在悬停提示里
    expect(within(second).getByText('未识别账号')).toHaveAttribute('title', '0e1d2c3b-4a59-4687-9a0b-1c2d3e4f5a6b')
    expect(within(second).getByText('custom.action')).toBeInTheDocument()
    expect(auditActionName('billing.order.read')).toBe('查看会员收费')
    expect(auditActorName('系统任务')).toBe('系统任务')
    // 短信登录的账号，登录名是内部编号，只写姓名
    expect(auditActorName(actor, [user(actor, '示例成员甲', 'sms_7431913d98b7339b')])).toBe('示例成员甲')
  })

  it('按页码向后端取：翻页、基地、结果、时间先后和按姓名搜都进参数', async () => {
    readPage.mockImplementation(async (path: string) => ({ data: Array.from({ length: 20 }, (_, i) => event(`${path}-${i}`)), nextCursor: null, total: 4321 }))
    const stations = [{ id: 's1', code: 'A', name: '甲基地', organization: '甲公司' }, { id: 's2', code: 'B', name: '乙基地', organization: '乙公司' }] as AdminSnapshot['stations']
    render(<AuditPage audit={[]} users={[user(actor, '张小明', 'zhang'), user('u2', '张大海', 'hai')]} stations={stations} />)
    await screen.findByRole('table', { name: '系统审计' })
    expect(Object.fromEntries(asked())).toEqual({ limit: '20', offset: '0' })
    expect(screen.getByRole('navigation', { name: '系统审计翻页' })).toHaveTextContent('1–20 / 4,321 条')
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    await waitFor(() => expect(asked().get('offset')).toBe('20'))
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: 's2' } })
    fireEvent.change(screen.getByLabelText('结果'), { target: { value: 'DENIED' } })
    await waitFor(() => expect(Object.fromEntries(asked())).toEqual({ limit: '20', offset: '0', station_id: 's2', result: 'DENIED' }))
    fireEvent.click(screen.getByRole('button', { name: '时间' }))
    await waitFor(() => expect(asked().get('oldest_first')).toBe('true'))
    fireEvent.change(screen.getByLabelText('搜索系统审计'), { target: { value: '小明' } })
    await waitFor(() => expect(asked().get('q')).toBe(actor))
    fireEvent.change(screen.getByLabelText('搜索系统审计'), { target: { value: '张' } })
    expect(screen.getByText('有 2 个人对得上，请写全名')).toBeInTheDocument()
  })
})

describe('备份恢复与外部对接', () => {
  const items: AdminSnapshot['recoveryIntegrations'] = [{ id: 'rec-1', type: '备份', target: '主库每日全量备份', status: '已验证', checkedAt: '2026-11-18 02:00', source: 'ADMIN_MANAGED' }]
  const jobs = [{ id: 'job-1', type: 'AUDIT', status: '待处理', createdAt: '2026-11-18 03:00', source: 'ADMIN_MANAGED' as const, version: 2 }]

  it('点类型打开证据详情；导出面板按角色显示', () => {
    const onDetail = vi.fn()
    const { unmount } = render(<RecoveryPage items={items} jobs={jobs} roles={['VIEWER']} onRefresh={vi.fn()} onDetail={vi.fn()} />)
    expect(screen.queryByText('创建审计/确权证据导出任务')).not.toBeInTheDocument()
    unmount()
    render(<RecoveryPage items={items} jobs={jobs} roles={['AUDITOR']} onRefresh={vi.fn()} onDetail={onDetail} />)
    expect(screen.getByText('创建审计/确权证据导出任务')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /^备份/ }))
    expect(onDetail).toHaveBeenCalledWith(expect.objectContaining({ title: '备份', subtitle: 'rec-1', facts: [['对象', '主库每日全量备份'], ['状态', '已验证'], ['检查时间', '2026-11-18 02:00'], ['来源', expect.any(String)]] }))
  })

  it('任务详情读取服务端摘要；读取失败给出可读错误', async () => {
    const onDetail = vi.fn()
    read.mockResolvedValueOnce({ status: 'SUCCEEDED', input_hash: 'abc', version: 3 }).mockRejectedValueOnce(new Error('ADMIN_HTTP_403'))
    render(<RecoveryPage items={items} jobs={jobs} roles={['VIEWER']} onRefresh={vi.fn()} onDetail={onDetail} />)
    expect(screen.getByRole('heading', { name: '导出任务状态' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
    await waitFor(() => expect(onDetail).toHaveBeenCalledWith(expect.objectContaining({ title: '任务详情', subtitle: 'job-1', facts: expect.arrayContaining([['输入哈希', 'abc'], ['版本', '3']]) })))
    expect(read).toHaveBeenCalledWith('/system/jobs/job-1')
    fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
    await waitFor(() => expect(onDetail).toHaveBeenLastCalledWith(expect.objectContaining({ title: '任务详情读取失败' })))
  })

  it('导出任务最新的在前，每页 20 条，可筛状态', () => {
    const many = Array.from({ length: 30 }, (_, i) => ({ id: `job-${i}`, type: 'AUDIT', status: i === 3 ? '已失败' : '已成功', createdAt: `2026-11-${String(i + 1).padStart(2, '0')}T03:00:00+08:00`, source: 'ADMIN_MANAGED' as const }))
    render(<RecoveryPage items={[]} jobs={many} roles={['VIEWER']} onRefresh={vi.fn()} onDetail={vi.fn()} />)
    const rows = () => within(screen.getByRole('table', { name: '导出任务状态' })).getAllByRole('row').slice(1)
    expect(rows()).toHaveLength(20)
    expect(within(rows()[0]).getByTitle('2026-11-30T03:00:00+08:00')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('状态'), { target: { value: '已失败' } })
    expect(rows()).toHaveLength(1)
  })
})
