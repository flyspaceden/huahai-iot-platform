import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import ApprovalWorkspace from './ApprovalWorkspace'
import { forgetLists } from './design/useListView'
import type { AdminSnapshot } from './types'
const { adminApi } = vi.hoisted(() => ({ adminApi: { mode: 'api', read: vi.fn(), mutate: vi.fn() } }))
vi.mock('./api', () => ({ adminApi }))
const data = { approvals: [{ id: 'request-1', action: 'gateway.activate', type: 'gateway.activate', target: 'gateway-1', applicant: 'maker', rawStatus: 'PENDING_REVIEW', status: '待审批' }], stations: [], organizations: [], gateways: [{ id: 'gateway-1', name: '阳江采集网关' }], sensors: [], batches: [], identityUsers: [{ id: 'maker', name: '申请人员' }], moduleAvailability: { approvals: true } } as unknown as AdminSnapshot
const detail = { request_id: 'request-1', action: 'gateway.activate', object_id: 'gateway-1', object_type: 'gateway', status: 'PENDING_REVIEW', payload: { target_status: 'ACTIVE', credential_binding_hash: 'b'.repeat(64) }, payload_hash: 'a'.repeat(64), created_by: 'maker', expires_at: '2099-01-01T00:00:00Z', version: 2, reviews: [] }
const renderPage = (roles = ['REVIEWER'], snapshot = data, onRefresh = vi.fn()) => render(<ApprovalWorkspace data={snapshot} roles={roles} onRefresh={onRefresh} />)
const open = async () => { fireEvent.click(screen.getAllByRole('button', { name: '查看申请' })[0]); return screen.findByText('冻结申请内容') }
describe('审批工作区', () => {
  beforeEach(() => { forgetLists(); adminApi.read.mockReset(); adminApi.read.mockResolvedValue(detail); adminApi.mutate.mockReset(); adminApi.mutate.mockResolvedValue({}); adminApi.mode = 'api' })
  afterEach(() => { cleanup(); vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })
  it('读取详情后自动绑定冻结hash，只有一个抽屉且不暴露技术校验码输入', async () => {
    const refresh = vi.fn(); renderPage(['REVIEWER'], data, refresh); await open()
    expect(adminApi.read).toHaveBeenCalledWith('/change-requests/request-1')
    expect(screen.getAllByRole('dialog')).toHaveLength(1)
    expect(screen.queryByDisplayValue(detail.payload_hash)).not.toBeInTheDocument()
    expect(screen.queryByText('b'.repeat(64))).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: '提交审核决定' })).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
    await waitFor(() => expect(refresh).toHaveBeenCalledOnce())
    expect(adminApi.mutate).toHaveBeenCalledWith('/change-requests/request-1/reviews', 'POST', { decision: 'APPROVE', payload_hash: detail.payload_hash }, { idempotencyKey: expect.any(String) })
  })
  it.each([{ status: 'APPROVED', payload_hash: '' }, { status: 'UNRECOGNIZED' }, { expires_at: '2020-01-01T00:00:00Z' }])('状态异常、缺hash或过期时失败关闭 %j', async overrides => {
    adminApi.read.mockResolvedValue({ ...detail, ...overrides }); renderPage(); await open()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })
  it('查看角色不能审核；服务端双人复核拒绝用中文反馈', async () => {
    const view = renderPage(['VIEWER']); await open()
    expect(screen.queryByRole('button', { name: '提交审核决定' })).not.toBeInTheDocument()
    view.rerender(<ApprovalWorkspace data={data} roles={['REVIEWER']} onRefresh={vi.fn()} />)
    adminApi.mutate.mockRejectedValueOnce({ reasonCode: 'CHANGE_REQUEST_SELF_REVIEW_FORBIDDEN' })
    fireEvent.click(screen.getByRole('checkbox')); fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('申请人与审核人不能是同一人')
  })
  it('农事批次不能通过旧已批准的取消申请改变状态', async () => {
    adminApi.read.mockResolvedValue({ ...detail, action: 'batch.cancel', object_id: 'farm-batch', status: 'APPROVED' })
    renderPage(['PLATFORM_SUPER_ADMIN'], { ...data, batches: [{ id: 'farm-batch', name: '农事草鱼批次', farmManaged: true }], approvals: [{ ...data.approvals[0], action: 'batch.cancel', objectId: 'farm-batch', rawStatus: 'APPROVED' }] } as unknown as AdminSnapshot)
    fireEvent.click(screen.getByRole('radio', { name: /^全部/ }))
    await open()
    expect(screen.queryByRole('button', { name: '应用已批准申请' })).not.toBeInTheDocument()
    expect(screen.getByRole('link', { name: '打开批次与作业' })).toHaveAttribute('href', '/?workspace=farm&farm-section=production&farm-view=batches')
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })
  it('重复点击被锁定，网络结果不确定时必须重新读取，核验后重试复用幂等键', async () => {
    let reject!: (reason: unknown) => void
    adminApi.mutate.mockImplementationOnce(() => new Promise((_resolve, failed) => { reject = failed }))
    renderPage(); await open(); fireEvent.click(screen.getByRole('checkbox'))
    const button = screen.getByRole('button', { name: '提交审核决定' }); fireEvent.click(button); fireEvent.click(button)
    expect(adminApi.mutate).toHaveBeenCalledOnce()
    await act(async () => reject({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }))
    expect(adminApi.mutate).toHaveBeenCalledOnce()
    expect(screen.queryByLabelText('审核决定')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '提交审核决定' })).not.toBeInTheDocument()
    expect(screen.getByText(/审核决定已锁定/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '重新读取详情' }))
    await screen.findByRole('button', { name: '提交审核决定' })
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledTimes(2))
    expect(adminApi.mutate.mock.calls[0][3].idempotencyKey).toBe(adminApi.mutate.mock.calls[1][3].idempotencyKey)
  })
  it('详情请求关闭后返回不会重新打开；搜索分页不生成成倍表单', async () => {
    let resolve!: (value: typeof detail) => void
    adminApi.read.mockImplementationOnce(() => new Promise(done => { resolve = done }))
    const many = { ...data, approvals: Array.from({ length: 45 }, (_, index) => ({ ...data.approvals[0], id: `request-${index}` })) }
    renderPage(['REVIEWER'], many)
    expect(screen.getAllByRole('button', { name: '查看申请' })).toHaveLength(20)
    fireEvent.click(screen.getAllByRole('button', { name: '查看申请' })[0])
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '关闭编辑' }))
    await act(async () => resolve({ ...detail, request_id: 'request-0' }))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '下一页' }))
    expect(screen.getByRole('navigation', { name: '申请翻页' })).toHaveTextContent('21–40 / 45 条')
    fireEvent.change(screen.getByLabelText('搜索申请'), { target: { value: '不存在' } })
    expect(screen.getByText('没有符合条件的申请')).toBeInTheDocument()
  })
  it('默认只显示待审批的申请，可切换查看全部', () => {
    const rows = ['PENDING_REVIEW', 'DRAFT', 'APPROVED', 'REJECTED'].map((rawStatus, index) => ({ ...data.approvals[0], id: `request-${index}`, rawStatus }))
    renderPage(['REVIEWER'], { ...data, approvals: rows } as AdminSnapshot)
    expect(screen.getByRole('radio', { name: /^待审批/ })).toBeChecked()
    expect(screen.getAllByRole('button', { name: '查看申请' })).toHaveLength(1)
    fireEvent.click(screen.getByRole('radio', { name: /^全部/ }))
    expect(screen.getAllByRole('button', { name: '查看申请' })).toHaveLength(4)
    cleanup()
    renderPage(['REVIEWER'], { ...data, approvals: rows.slice(1) } as AdminSnapshot)
    expect(screen.getByText('当前没有待审批的申请。切换到“全部”可查看其他状态的申请。')).toBeInTheDocument()
  })
  it('先交的在前，可换最近的在前；多个基地时能按基地筛', () => {
    const rows = Array.from({ length: 8 }, (_, index) => ({ ...data.approvals[0], id: `request-${index}`, stationCode: index % 2 ? 'A' : 'B', submittedAt: `2026-12-0${8 - index}T08:00:00+08:00` }))
    renderPage(['REVIEWER'], { ...data, approvals: rows, stations: [{ code: 'A', name: '甲基地' }, { code: 'B', name: '乙基地' }] } as AdminSnapshot)
    const times = () => screen.getAllByTitle(/^2026-12-/).map(node => node.title.slice(8, 10))
    expect(times()).toEqual(['01', '02', '03', '04', '05', '06', '07', '08'])
    fireEvent.click(screen.getByRole('button', { name: '提交时间' }))
    expect(times()[0]).toBe('08')
    fireEvent.change(screen.getByLabelText('基地'), { target: { value: 'A' } })
    expect(times()).toEqual(['07', '05', '03', '01'])
  })
  it('会话失效触发统一退出而不显示裸原因码', async () => {
    adminApi.read.mockRejectedValueOnce({ reasonCode: 'AUTH_SESSION_REVOKED' })
    const listener = vi.fn(); window.addEventListener('huahai-admin-session-ended', listener)
    renderPage(); fireEvent.click(screen.getByRole('button', { name: '查看申请' }))
    await waitFor(() => expect(listener).toHaveBeenCalledOnce())
    window.removeEventListener('huahai-admin-session-ended', listener)
  })
  it.each([
    { status: 'DRAFT', role: 'STATION_OPERATOR', button: '提交审批', route: 'submit', body: {} },
    { status: 'APPROVED', role: 'REVIEWER', button: '应用已批准申请', route: 'apply', body: { payload_hash: detail.payload_hash } },
  ])('按照最新详情状态执行 $route，不使用列表中的旧状态', async item => {
    adminApi.read.mockResolvedValue({ ...detail, status: item.status })
    renderPage([item.role])
    fireEvent.click(screen.getByRole('button', { name: '查看申请' }))
    const button = await screen.findByRole('button', { name: item.button })
    fireEvent.click(screen.getByRole('checkbox')); fireEvent.click(button)
    await waitFor(() => expect(adminApi.mutate).toHaveBeenCalledWith(`/change-requests/request-1/${item.route}`, 'POST', item.body, { idempotencyKey: expect.any(String) }))
  })
  it('全局基地或授权范围移除申请后关闭旧详情，不能继续提交', async () => {
    const view = renderPage(); await open()
    fireEvent.click(screen.getByRole('checkbox'))
    view.rerender(<ApprovalWorkspace data={{ ...data, approvals: [] }} roles={['REVIEWER']} onRefresh={vi.fn()} />)
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '提交审核决定' })).not.toBeInTheDocument()
    expect(adminApi.mutate).not.toHaveBeenCalled()
  })
  it('移除范围后忽略旧详情请求及旧写入成功回调', async () => {
    let resolveRead!: (value: typeof detail) => void
    adminApi.read.mockImplementationOnce(() => new Promise(done => { resolveRead = done }))
    const refresh = vi.fn(), view = renderPage(['REVIEWER'], data, refresh)
    fireEvent.click(screen.getByRole('button', { name: '查看申请' }))
    view.rerender(<ApprovalWorkspace data={{ ...data, approvals: [] }} roles={['REVIEWER']} onRefresh={refresh} />)
    await act(async () => resolveRead(detail))
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    view.rerender(<ApprovalWorkspace data={data} roles={['REVIEWER']} onRefresh={refresh} />)
    await open()
    let resolveWrite!: (value: object) => void
    adminApi.mutate.mockImplementationOnce(() => new Promise(done => { resolveWrite = done }))
    fireEvent.click(screen.getByRole('checkbox')); fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
    view.rerender(<ApprovalWorkspace data={{ ...data, approvals: [] }} roles={['REVIEWER']} onRefresh={refresh} />)
    await act(async () => resolveWrite({}))
    expect(refresh).not.toHaveBeenCalled()
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.queryByText(/审核决定已记录/)).not.toBeInTheDocument()
  })
  it('不确定写入重读失败仍保持锁定，不允许新决定', async () => {
    renderPage(); await open()
    adminApi.mutate.mockRejectedValueOnce({ reasonCode: 'ADMIN_HTTP_502' })
    fireEvent.click(screen.getByRole('checkbox')); fireEvent.click(screen.getByRole('button', { name: '提交审核决定' }))
    await screen.findByText(/审核决定已锁定/)
    adminApi.read.mockRejectedValueOnce({ reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' })
    fireEvent.click(screen.getByRole('button', { name: '重新读取详情' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '重新读取详情' })).toBeEnabled())
    expect(screen.queryByLabelText('审核决定')).not.toBeInTheDocument()
    expect(adminApi.mutate).toHaveBeenCalledOnce()
  })
  it('已有账号维护family用中文说明共用范围影响，保留原审批入口', async () => {
    adminApi.read.mockResolvedValue({ ...detail, action: 'iam.access.maintain', object_type: 'admin_user_access', status: 'DRAFT', payload: { operation: 'REVOKE_ROLE', role_code: 'VIEWER', reason: '岗位调整' } })
    renderPage(['PLATFORM_SUPER_ADMIN'], { ...data, approvals: [{ ...data.approvals[0], action: 'iam.access.maintain', rawStatus: 'DRAFT' }] } as AdminSnapshot); fireEvent.click(screen.getByRole('radio', { name: /^全部/ })); fireEvent.click(screen.getByRole('button', { name: '查看申请' })); await screen.findByText('待提交内容')
    expect(screen.getAllByText('维护已有账号访问').length).toBeGreaterThan(0); expect(screen.getByText('撤销选中既有角色（共用范围保留）')).toBeVisible(); expect(screen.getByRole('button', { name: '提交审批' })).toBeInTheDocument()
  })

  it('只读长对象编号默认简写并复制原值，冻结hash和真实审批payload不缩改', async () => {
    const id='11111111-1111-4111-8111-111111111111', applicant='22222222-2222-4222-8222-222222222222', copy=vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:copy}})
    adminApi.read.mockResolvedValue({ ...detail, object_id:id, created_by:applicant, payload:{ organization_ids:[id] } })
    renderPage(['REVIEWER'], { ...data, approvals:[{...data.approvals[0],objectId:id,target:id,applicant}], identityUsers:[] } as AdminSnapshot)
    expect(screen.queryByText(id)).not.toBeInTheDocument(); const cell=screen.getAllByRole('row')[1].querySelectorAll('td')[1]
    expect(cell).toHaveTextContent('…'); expect(cell).not.toHaveTextContent(id); fireEvent.click(within(cell).getByRole('button',{name:'复制完整编号'})); await waitFor(()=>expect(copy).toHaveBeenCalledWith(id))
    await open(); expect(screen.queryByText(detail.payload_hash)).not.toBeInTheDocument(); expect(document.querySelector('button button')).toBeNull()
    fireEvent.click(screen.getByRole('checkbox')); fireEvent.click(screen.getByRole('button',{name:'提交审核决定'})); await waitFor(()=>expect(adminApi.mutate).toHaveBeenCalled())
    expect(adminApi.mutate.mock.calls[0][2]).toEqual({decision:'APPROVE',payload_hash:detail.payload_hash})
  })

  it('原IAM申请链接按真实GET定位并继续原审批，不依赖当前目录页包含该记录', async () => {
    window.history.replaceState(null,'','/?workspace=approvals&request_id=original-iam')
    adminApi.read.mockResolvedValue({...detail,request_id:'original-iam',action:'iam.access.maintain',object_type:'admin_user_access',status:'DRAFT',payload:{operation:'REVOKE_ROLE',role_code:'VIEWER',reason:'原申请原因'}})
    renderPage(['PLATFORM_SUPER_ADMIN'], {...data,approvals:[]} as AdminSnapshot);await screen.findByText('待提交内容');expect(adminApi.read).toHaveBeenCalledWith('/change-requests/original-iam');fireEvent.click(screen.getByRole('checkbox'));fireEvent.click(screen.getByRole('button',{name:'提交审批'}));await waitFor(()=>expect(adminApi.mutate).toHaveBeenCalledWith('/change-requests/original-iam/submit','POST',{},{idempotencyKey:expect.any(String)}))
  })
})
