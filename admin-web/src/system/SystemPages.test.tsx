import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AuditPage, HealthPage, RecoveryPage, auditActorName } from './SystemPages'
import type { AdminSnapshot } from '../types'

const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read } }))
beforeEach(() => read.mockReset())

const health: AdminSnapshot['systemHealth'] = Array.from({ length: 23 }, (_, i) => ({ component: `组件${i}`, status: i % 2 ? '离线' : '正常', checkedAt: `2026-11-18 0${i % 10}:00`, evidence: `探测返回 ${200 + i}`, source: 'DEVICE' }))

describe('系统健康', () => {
  it('标题、来源、状态标签与每页 20 条分页', () => {
    render(<HealthPage health={health} />)
    expect(screen.getByRole('heading', { name: '系统健康' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('已加载 23 条')
    const table = screen.getByRole('table', { name: '系统健康' })
    expect(within(table).getAllByRole('row')).toHaveLength(21)
    expect(within(table).getAllByText('离线').length).toBeGreaterThan(0)
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(within(screen.getByRole('table', { name: '系统健康' })).getAllByRole('row')).toHaveLength(4)
    expect(screen.getByText('第 2/2 页')).toBeInTheDocument()
  })

  it('搜索按组件、状态、证据匹配，清除后恢复；无结果时提示', () => {
    render(<HealthPage health={health} />)
    fireEvent.change(screen.getByLabelText('搜索系统健康'), { target: { value: '探测返回 222' } })
    expect(screen.getByRole('status')).toHaveTextContent('本次加载匹配 1 条')
    expect(screen.getByText('组件22')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('搜索系统健康'), { target: { value: '不存在' } })
    expect(screen.getByText('没有匹配结果，请调整搜索条件。')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '清除搜索' }))
    expect(screen.getByRole('status')).toHaveTextContent('已加载 23 条')
  })

  it('没有记录时显示空状态', () => {
    render(<HealthPage health={[]} />)
    expect(screen.getByText('当前范围暂无记录。')).toBeInTheDocument()
  })
})

describe('系统审计', () => {
  it('显示时间、操作人、对象与结果', () => {
    render(<AuditPage audit={[{ id: 'a1', at: '2026-11-18 01:00', action: '登录', actor: '示例值班员', target: '公司成员权限', result: '拒绝', reasonCode: '', source: 'ADMIN_MANAGED' }]} />)
    expect(screen.getByRole('heading', { name: '系统审计' })).toBeInTheDocument()
    const row = within(screen.getByRole('table', { name: '系统审计' })).getAllByRole('row')[1]
    for (const text of ['2026-11-18 01:00', '示例值班员', '公司成员权限', '拒绝']) expect(within(row).getByText(text)).toBeInTheDocument()
  })
  it('ISO 时间显示为短格式（完整时间在 title），操作人显示姓名与账号而不是编号', () => {
    const actor = '7f3c2a10-1b2c-4d5e-8f90-a1b2c3d4e5f6'
    render(<AuditPage audit={[
      { id: 'a2', at: '2026-11-20T02:57:59.141244+08:00', action: '登录', actor, target: '后台', result: '成功', reasonCode: '', source: 'ADMIN_MANAGED' },
      { id: 'a3', at: '2026-11-20T03:00:00+08:00', action: '登录', actor: '0e1d2c3b-4a59-4687-9a0b-1c2d3e4f5a6b', target: '后台', result: '成功', reasonCode: '', source: 'ADMIN_MANAGED' },
    ]} users={[{ id: actor, name: '示例成员甲', login: 'member_a', role: '', session: '', source: 'ADMIN_MANAGED' }]} />)
    const [, first, second] = within(screen.getByRole('table', { name: '系统审计' })).getAllByRole('row')
    const time = within(first).getByTitle('2026-11-20T02:57:59.141244+08:00')
    expect(time.textContent).toMatch(/^(2026-)?11-20 02:57:59$/)
    expect(within(first).getByText('示例成员甲（member_a）')).toBeInTheDocument()
    expect(within(first).queryByText(/7f3c2a10/)).not.toBeInTheDocument()
    // 账号列表里找不到：不显示截断编号，完整编号在悬停提示里
    expect(within(second).getByText('未识别账号')).toHaveAttribute('title', '0e1d2c3b-4a59-4687-9a0b-1c2d3e4f5a6b')
    expect(auditActorName('系统任务')).toBe('系统任务')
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
})
