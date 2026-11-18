import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import ManagedJoinRequests from './ManagedJoinRequests'
import { FarmClient, FarmRequestError } from './api/farm'
import { joinApplicantName, joinRequestTime } from './joinRequestDisplay'
const first = { request_id: 'join-a', organization_id: 'company-b', organization_name: '乙公司', user_id: 'user-a', applicant_name: '王师傅', contact_phone: null, display_name: '微信昵称', created_at: '2026-11-12T09:08:07+08:00', status: 'PENDING', version: 3 }
const page = (items: unknown[], has_more = false, next_cursor: string | null = null) => ({ items, has_more, next_cursor })
const start = () => { const original = vi.mocked(FarmClient.prototype.request).getMockImplementation()!; vi.mocked(FarmClient.prototype.request).mockImplementation(async (...args) => { if(args[0].includes('/members?q=')) return {items:[],has_more:false,next_cursor:null}; if(args[0].endsWith('/bootstrap')) return { member:{user_id:'actor',is_company_permission_owner:true},permission_catalog:[] }; if(args[0].endsWith('/permission-resources')) return {stations:[],groups:[],units:[],warehouses:[]}; return original(...args) }); const pending = vi.fn(), saved = vi.fn(); render(<ManagedJoinRequests disabled={false} onPendingChange={pending} onSaved={saved} />); return { pending, saved } }
afterEach(() => vi.restoreAllMocks())
it('以固定中国时区显示秒，旧姓名不从昵称推断', () => { expect(joinRequestTime(first.created_at)).toBe('2026-11-12 09:08:07'); expect(joinRequestTime('2026-11-12T01:08:07Z')).toBe('2026-11-12 09:08:07'); expect(joinRequestTime('bad')).toBe('时间待核对'); expect(joinApplicantName(null)).toBe('未填写姓名'); expect(joinApplicantName('新用户')).toBe('未填写姓名') })
it('不选公司直接显示首屏申请，由用户点击下一页才读取后续页', async () => {
  const request = vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async path => path.includes('cursor=next') ? page([{ ...first, request_id: 'join-b', organization_name: '甲公司', applicant_name: null, contact_phone: '13800138000' }]) : page([first], true, 'next'))
  start(); expect(await screen.findByText('乙公司')).toBeVisible(); expect(screen.getByText('本页 1 条')).toBeVisible(); expect(request).toHaveBeenCalledTimes(1); expect(screen.getByRole('button', { name: '处理申请' })).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '下一页' })); expect(await screen.findByText('未填写姓名')).toBeVisible(); expect(screen.getByText('甲公司')).toBeVisible(); expect(screen.getByText('13800138000')).toBeVisible(); expect(screen.getByText('2026-11-12 09:08:07')).toBeVisible(); expect(screen.queryByText('微信昵称')).not.toBeInTheDocument(); expect(request).toHaveBeenCalledTimes(2); expect(request.mock.calls.every(([path]) => path.startsWith('/me/managed-join-requests?'))).toBe(true); fireEvent.click(screen.getByRole('button', { name: '返回首页' })); expect(await screen.findByText('乙公司')).toBeVisible()
})
it('第二页读取缓慢时第一条仍可见可处理，且不预读第二页', async () => {
  let resolveNext: (value: unknown) => void = () => {}
  const request = vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async path => path.includes('cursor=next') ? new Promise(resolve => { resolveNext = resolve }) : page([first], true, 'next'))
  start(); expect(await screen.findByText('乙公司')).toBeVisible(); expect(request).toHaveBeenCalledTimes(1); fireEvent.click(screen.getByRole('button', { name: '下一页' })); await waitFor(() => expect(request).toHaveBeenCalledTimes(2)); expect(screen.getByText('乙公司')).toBeVisible(); expect(screen.getByRole('button', { name: '处理申请' })).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '处理申请' })); expect(await screen.findByRole('dialog', { name: '处理公司加入申请' })).toBeVisible(); await act(async () => resolveNext(page([{ ...first, request_id: 'join-b', organization_name: '甲公司' }]))); expect(screen.getByRole('dialog', { name: '处理公司加入申请' })).toBeVisible()
})
it('第二页失败保留当前页和可处理申请，下一页可原地重试', async () => {
  let fail = true
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async path => { if (path.includes('cursor=next') && fail) throw new Error('读取失败'); return path.includes('cursor=next') ? page([{ ...first, request_id: 'join-b', organization_name: '甲公司' }]) : page([first], true, 'next') })
  start(); await screen.findByText('乙公司'); fireEvent.click(screen.getByRole('button', { name: '下一页' })); await screen.findByRole('alert'); expect(screen.getByText('乙公司')).toBeVisible(); expect(screen.getByText('本页 1 条')).toBeVisible(); expect(screen.getByRole('button', { name: '处理申请' })).toBeEnabled(); fail = false; fireEvent.click(screen.getByRole('button', { name: '下一页' })); expect(await screen.findByText('甲公司')).toBeVisible();fireEvent.click(screen.getByRole('button',{name:'上一页'}));expect(await screen.findByText('乙公司')).toBeVisible(); expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
it('首屏失败不显示零申请或空态，刷新可恢复', async () => {
  let fail = true
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async () => { if (fail) throw new Error('读取失败'); return page([first]) })
  start(); await screen.findByRole('alert'); expect(screen.queryByText('本页 0 条')).not.toBeInTheDocument(); expect(screen.queryByText('暂无待处理加入申请。')).not.toBeInTheDocument(); fail = false; fireEvent.click(screen.getByRole('button', { name: '刷新申请' })); expect(await screen.findByRole('button', { name: '处理申请' })).toBeVisible()
})
it('普通成员403无申请数据；空列表显示明确空态', async () => {
  vi.spyOn(FarmClient.prototype, 'request').mockRejectedValue(new FarmRequestError('SCOPE_FORBIDDEN', '无权限', 403)); start(); await waitFor(() => expect(screen.queryByRole('region', { name: '待处理加入申请' })).not.toBeInTheDocument())
})
it('按目标公司提交，未知结果重试保持原UUID和CAS，仅一次已确认回执关闭', async () => {
  const bodies: unknown[] = []; const paths: string[] = []; let writes = 0
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (path, method, body) => { paths.push(path); if (method === 'POST') { bodies.push(body); writes++; if (writes === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络连接失败'); return { request_id: 'join-a', user_id: 'user-a', status: 'APPROVED', version: 4, membership_id: 'member-a', onboarding_result:{membership_id:'member-a',version:1,status:'ACTIVE',role_code:'FARMER',scope_mode:'SCOPED',configured:[],farm_access_summary:{state:'ACTIVE'}} } } return page(writes > 1 ? [] : [first]) })
  const { saved, pending } = start(); fireEvent.click(await screen.findByRole('button', { name: '处理申请' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); expect(dialog.getByText('乙公司')).toBeVisible(); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'APPROVED' } }); fireEvent.change(dialog.getByLabelText(/补充说明|未通过原因/), { target: { value: '资料已核对' } }); await waitFor(() => expect(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })).toBeEnabled()); fireEvent.click(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })); fireEvent.click(await dialog.findByRole('button', { name: '核对本次结果' })); await screen.findByText('申请已处理，成员配置已保存。'); expect(bodies).toHaveLength(2); expect(bodies[0]).toEqual(bodies[1]); expect(bodies[0]).toMatchObject({ expected_version: 3, decision: 'APPROVED', reason: '资料已核对', client_command_id: expect.any(String) }); expect(paths.filter(path => path.includes('/decision'))).toEqual(['/organizations/company-b/join-requests/join-a/decision', '/organizations/company-b/join-requests/join-a/decision']); expect(paths.some(path => path.includes('company-context'))).toBe(false); expect(saved).toHaveBeenCalledTimes(1); expect(pending).toHaveBeenCalledWith(true)
})
it('刷新期间的旧请求不能覆盖新权限范围', async () => {
  let resolveOld: (value: unknown) => void = () => {}; let calls = 0
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async () => { calls++; if (calls === 1) return new Promise(resolve => { resolveOld = resolve }); return page([{ ...first, request_id: 'join-new', organization_name: '新范围公司' }]) })
  start(); act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await screen.findByText('新范围公司'); await act(async () => resolveOld(page([first]))); await waitFor(() => expect(screen.queryByText('乙公司')).not.toBeInTheDocument())
})

it('回执目标或版本不一致时保留原审批，不能宣称成功', async () => {
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (_path, method) => method === 'POST' ? { request_id: 'other', status: 'APPROVED', version: 4 } : page([first]))
  const { saved } = start(); fireEvent.click(await screen.findByRole('button', { name: '处理申请' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'APPROVED' } }); fireEvent.change(dialog.getByLabelText(/补充说明|未通过原因/), { target: { value: '已核对' } }); await waitFor(() => expect(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })).toBeEnabled()); fireEvent.click(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })); expect(await dialog.findByText('审批结果尚未确认，请核对原操作。')).toBeVisible(); expect(dialog.getByRole('button', { name: '核对本次结果' })).toBeEnabled(); expect(saved).not.toHaveBeenCalled()
})
it('权限刷新为403时保留未知结果的原审批表单', async () => {
  let forbidden = false
  vi.spyOn(FarmClient.prototype, 'request').mockImplementation(async (_path, method) => { if (method === 'POST') throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络连接失败'); if (forbidden) throw new FarmRequestError('SCOPE_FORBIDDEN', '无权限', 403); return page([first]) })
  start(); fireEvent.click(await screen.findByRole('button', { name: '处理申请' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'REJECTED' } }); fireEvent.change(dialog.getByLabelText(/补充说明|未通过原因/), { target: { value: '资料不足' } }); await waitFor(() => expect(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })).toBeEnabled()); fireEvent.click(dialog.getByRole('button', { name: /通过并开通|确认未通过/ })); await dialog.findByRole('button', { name: '核对本次结果' }); forbidden = true; act(() => window.dispatchEvent(new Event('huahai-permissions-changed'))); await waitFor(() => expect(screen.queryByText('正在读取加入申请…')).not.toBeInTheDocument()); expect(dialog.getByRole('button', { name: '核对本次结果' })).toBeVisible(); expect(dialog.getByLabelText(/补充说明|未通过原因/)).toHaveValue('资料不足')
})

it('批准补充说明选填，拒绝原因必填，保留reason字段语义', async () => {
  vi.spyOn(FarmClient.prototype, 'request').mockResolvedValue(page([first])); start(); fireEvent.click(await screen.findByRole('button', { name: '处理申请' })); const dialog = within(await screen.findByRole('dialog', { name: '处理公司加入申请' })); fireEvent.change(dialog.getByLabelText('处理决定'), { target: { value: 'REJECTED' } }); const reason = dialog.getByLabelText('未通过原因') as HTMLTextAreaElement; expect(reason).toBeRequired(); expect(reason.checkValidity()).toBe(false); expect(dialog.queryByLabelText('更正／撤销原因')).not.toBeInTheDocument(); fireEvent.change(reason, { target: { value: '资料已核对' } }); expect(reason.checkValidity()).toBe(true)
})

it('处理记录使用服务端筛选且只读，撤回时间未知不捏造处理日期',async()=>{
 const request=vi.spyOn(FarmClient.prototype,'request').mockImplementation(async path=>page(path.includes('status=PROCESSED')?[{...first,status:'WITHDRAWN',decided_at:null,note:'基地选错了',decision_note:null}]:[first]));start();await screen.findByText('王师傅');fireEvent.change(screen.getByRole('combobox',{name:'申请状态'}),{target:{value:'PROCESSED'}});await screen.findByText('已撤回');fireEvent.click(screen.getByRole('button',{name:'查看记录'}));const detail=within(screen.getByRole('dialog',{name:'申请处理记录'}));expect(detail.getByText('基地选错了')).toBeVisible();expect(detail.queryByRole('button',{name:'通过并开通'})).not.toBeInTheDocument();expect(detail.getAllByText('未记录')).toHaveLength(2);expect(request.mock.calls.at(-1)?.[0]).toContain('status=PROCESSED')
})
