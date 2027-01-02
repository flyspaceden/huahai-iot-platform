// 保险公司页面：权限包说明、默认有效期、新建授权提交的字段、没选塘不能保存、收回两次确认、添加人员失败的中文提示。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AdminRequestError } from '../api/http'
import GrantMatrix from './GrantMatrix'
import InsurersPage from './InsurersPage'
import { BUILTIN_CATALOG, type AiReport, type AiReportList, type DisplayAccount, type Grant, type GrantOptions, type Insurer, type Member } from './insurers.api'
import { defaultValidUntil, grantStateLabel, insuredText, presetLabel, reportPeriodText, reportStateText } from './model'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate, readPage: async (path: string) => ({ data: await read(path), nextCursor: null }) } }))

const insurer: Insurer = { insurer_id: 'i1', name: '保险公司甲', status: 'ACTIVE', note: '', version: 1, member_count: 0, grant_count: 1, unit_count: 2, next_expiry: '2027-11-16', next_expiry_in_days: 352, camera_enabled: false, camera_version: 0 }
const options: GrantOptions = {
  organization: { id: 'o1', name: '华海公司' },
  stations: [{ station_id: 's1', name: '示例基地', units: [
    { unit_id: 'u1', name: '1 号塘', code: 'P1', unit_type: 'POND' }, { unit_id: 'u2', name: '2 号塘', code: 'P2', unit_type: 'POND' },
    { unit_id: 'u3', name: '3 号塘', code: 'P3', unit_type: 'POND' }, { unit_id: 'u4', name: '4 号塘', code: 'P4', unit_type: 'POND' },
  ] }],
}
const grant: Grant = {
  grant_id: 'g1', organization: { id: 'o1', name: '华海公司' },
  scope: { mode: 'UNITS', stations: [], units: [
    { unit_id: 'u3', name: '3 号塘', unit_type: 'POND', station_id: 's1', station_name: '示例基地' },
    { unit_id: 'u4', name: '4 号塘', unit_type: 'POND', station_id: 's1', station_name: '示例基地' },
  ] },
  categories: BUILTIN_CATALOG.categories.map(item => item.code), valid_from: '2026-11-17', valid_until: '2027-11-16',
  state: 'ACTIVE', expires_in_days: 352, note: '对虾养殖险', version: 3,
}

function serve(grants: Grant[] = [], members: Member[] = [], displays: DisplayAccount[] = [], insurers: Insurer[] = [insurer]) {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: insurers }
    if (path === '/insurers/i1/display-accounts') return { items: displays }
    if (path === '/insurers/i1/grants') return { items: grants }
    if (path === '/insurers/i1/members') return { items: members }
    if (path === '/insurers/i1/unit-matrix') return { groups: [] }
    if (path.startsWith('/organizations')) return [
      { organization_id: 'o1', name: '华海公司', status: 'ACTIVE', business_type: 'AQUACULTURE' },
      { organization_id: 'o2', name: '锦鲤园', status: 'ACTIVE', business_type: 'KOI' },
    ]
    if (path === '/insurers/grant-options?organization_id=o1') return options
    throw new Error(`unexpected ${path}`)
  })
}

beforeEach(() => { read.mockReset(); mutate.mockReset() })

it('presetLabel 说明加减', () => {
  expect(presetLabel(['PROFILE', 'READINGS', 'DEVICES', 'WEATHER', 'RECORDS', 'PHOTOS', 'DOCUMENTS', 'ALERTS'], BUILTIN_CATALOG)).toBe('承保核验，另加：预警')
  expect(presetLabel(BUILTIN_CATALOG.categories.map(item => item.code).filter(code => code !== 'RECORDS' && code !== 'CAMERA'), BUILTIN_CATALOG)).toBe('全部可看，去掉：养殖记录')
  expect(presetLabel(['PROFILE', 'READINGS', 'DEVICES', 'WEATHER'], BUILTIN_CATALOG)).toBe('基础监测')
})

it('生效中的授权一直显示剩余天数，最后 30 天才用警示色', () => {
  expect(grantStateLabel({ state: 'ACTIVE', expires_in_days: 200 })).toEqual({ text: '生效中 · 还剩 200 天到期', tone: 'ok' })
  expect(grantStateLabel({ state: 'ACTIVE', expires_in_days: 31 }).tone).toBe('ok')
  expect(grantStateLabel({ state: 'ACTIVE', expires_in_days: 30 })).toEqual({ text: '生效中 · 还剩 30 天到期', tone: 'warn' })
  expect(grantStateLabel({ state: 'PENDING', expires_in_days: null }).text).toBe('未开始')
})

it('defaultValidUntil 是一年减一天', () => {
  expect(defaultValidUntil('2026-11-29')).toBe('2027-11-28')
})

async function openNewGrant() {
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('button', { name: '＋ 新建授权' }))
  const drawer = await screen.findByRole('dialog', { name: '新建授权 · 保险公司甲' })
  fireEvent.change(within(drawer).getByRole('combobox', { name: /养殖公司/ }), { target: { value: 'o1' } })
  await within(drawer).findByRole('checkbox', { name: '3 号塘' })
  return drawer
}

it('新建授权提交的字段正确', async () => {
  serve()
  mutate.mockResolvedValue({ ...grant, grant_id: 'g2' })
  const drawer = await openNewGrant()
  expect(within(drawer).getByRole('combobox', { name: /养殖公司/ }).querySelectorAll('option')).toHaveLength(1)
  fireEvent.click(within(drawer).getByRole('radio', { name: '指定的塘和地块' }))
  fireEvent.click(within(drawer).getByRole('checkbox', { name: '3 号塘' }))
  fireEvent.click(within(drawer).getByRole('checkbox', { name: '4 号塘' }))
  fireEvent.click(within(drawer).getByRole('button', { name: /^承保核验/ }))
  fireEvent.click(within(drawer).getByRole('switch', { name: '预警' }))
  expect(within(drawer).getByText(/保险公司甲 可以看 华海公司 的 示例基地：3 号塘、4 号塘；数据：承保核验，另加：预警；/)).toBeVisible()
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  expect(mutate).toHaveBeenCalledTimes(1)
  const [path, method, body, opts] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/insurers/i1/grants', 'POST'])
  expect(body).toEqual({
    organization_id: 'o1', scope: { mode: 'UNITS', station_ids: [], unit_ids: ['u3', 'u4'] },
    categories: ['PROFILE', 'READINGS', 'DEVICES', 'ALERTS', 'RECORDS', 'PHOTOS', 'DOCUMENTS', 'WEATHER'],
    valid_from: expect.stringMatching(/^\d{4}-\d{2}-\d{2}$/), valid_until: defaultValidUntil(body.valid_from), note: '',
  })
  expect(opts).toEqual({ idempotencyKey: expect.any(String) })
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
})

it('没选任何塘时不能保存', async () => {
  serve()
  const drawer = await openNewGrant()
  expect(within(drawer).getByRole('button', { name: '保存授权' })).toBeDisabled()
  expect(within(drawer).getByText('请先勾选要给看的基地、塘或地块。')).toBeVisible()
})

it('收回要第二次确认', async () => {
  serve([grant])
  mutate.mockResolvedValue({ ...grant, state: 'REVOKED', version: 4 })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /华海公司/ })
  fireEvent.click(within(card).getByRole('button', { name: '收回' }))
  expect(mutate).not.toHaveBeenCalled()
  await act(async () => { fireEvent.click(within(card).getByRole('button', { name: '确认收回' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/grants/g1/revoke', 'POST', { expected_version: 3 }, { idempotencyKey: expect.any(String) })
})

it('添加人员失败时显示对应中文', async () => {
  serve()
  mutate.mockRejectedValue(new AdminRequestError('PHONE_BELONGS_TO_FARM', undefined, undefined, 409))
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: '人员' }))
  fireEvent.change(await screen.findByRole('textbox', { name: '姓名' }), { target: { value: '王经理' } })
  fireEvent.change(screen.getByRole('textbox', { name: '手机号' }), { target: { value: '13800000001' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '添加' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/members', 'POST', { display_name: '王经理', phone: '13800000001' }, { idempotencyKey: expect.any(String) })
  expect(await screen.findByRole('alert')).toHaveTextContent('这个手机号已经是养殖公司的人，不能再加为保险公司的人')
})

it('解除微信绑定要第二次确认', async () => {
  const member: Member = { insurer_member_id: 'm1', user_id: 'u1', display_name: '陈经理', phone: '13800135501', status: 'ACTIVE', wechat_bound: true, alert_push: true, oa_bound: false }
  serve([], [member])
  mutate.mockResolvedValue({ ...member, wechat_bound: false })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: '人员' }))
  fireEvent.click(await screen.findByRole('button', { name: '解除陈经理的微信绑定' }))
  expect(mutate).not.toHaveBeenCalled()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '确认解除' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/members/m1/unbind-wechat', 'POST', {}, { idempotencyKey: expect.any(String) })
  expect(await screen.findByText('还没登录过')).toBeVisible()
  expect(screen.queryByRole('button', { name: '解除陈经理的微信绑定' })).not.toBeInTheDocument()
})

it('人员表显示提醒状态', async () => {
  const base: Member = { insurer_member_id: 'm1', user_id: 'u1', display_name: '陈经理', phone: '13800135501', status: 'ACTIVE', wechat_bound: true, alert_push: true, oa_bound: true }
  serve([], [
    base,
    { ...base, insurer_member_id: 'm2', user_id: 'u2', display_name: '林查勘', phone: '13900207742', oa_bound: false },
    { ...base, insurer_member_id: 'm3', user_id: 'u3', display_name: '周主任', phone: '13700319028', alert_push: false },
  ])
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: '人员' }))
  const table = await screen.findByRole('table', { name: '保险公司人员' })
  expect(within(table).getByRole('columnheader', { name: '预警提醒' })).toBeVisible()
  const rowOf = (name: string) => within(table).getByText(name).closest('tr') as HTMLElement
  expect(within(rowOf('陈经理')).getByText('开 · 已绑服务号')).toBeVisible()
  expect(within(rowOf('林查勘')).getByText('开 · 未绑服务号')).toBeVisible()
  expect(within(rowOf('周主任')).getByText('已关闭')).toBeVisible()
  expect(within(rowOf('周主任')).queryByRole('button', { name: /提醒/ })).not.toBeInTheDocument()
})

const stale: Grant = { ...grant, scope: { ...grant.scope, units: [...grant.scope.units, { unit_id: 'u9', name: '9 号塘', unit_type: 'POND', station_id: 's1', station_name: '示例基地' }] } }

it('含停用塘的授权延期一年：原范围原样提交，unit_ids 仍含停用的那口', async () => {
  serve([stale])
  mutate.mockResolvedValue({ ...stale, valid_until: '2028-11-16', version: 4 })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /华海公司/ })
  await act(async () => { fireEvent.click(within(card).getByRole('button', { name: '延期一年' })) })
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(1))
  const [path, method, body] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/insurers/i1/grants/g1', 'PATCH'])
  expect(body.scope).toEqual({ mode: 'UNITS', station_ids: [], unit_ids: ['u3', 'u4', 'u9'] })
  expect(body.valid_until).toBe('2028-11-16')
  expect(screen.queryByText(/不再出现在授权里/)).not.toBeInTheDocument()
})

it('修改抽屉：原授权里停用的塘显示“（已停用）”并勾着，可以取消勾选', async () => {
  serve([stale])
  mutate.mockResolvedValue({ ...grant, version: 4 })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /华海公司/ })
  fireEvent.click(within(card).getByRole('button', { name: '修改' }))
  const drawer = await screen.findByRole('dialog', { name: '修改授权 · 保险公司甲' })
  const stopped = await within(drawer).findByRole('checkbox', { name: '9 号塘（已停用）' })
  expect(stopped).toBeChecked()
  expect(within(drawer).getByText(/示例基地：3 号塘、4 号塘、9 号塘（已停用）；/)).toBeVisible()
  fireEvent.click(stopped)
  expect(within(drawer).getByText(/示例基地：3 号塘、4 号塘；/)).toBeVisible()
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  const [path, method, body] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/insurers/i1/grants/g1', 'PATCH'])
  expect(body.scope).toEqual({ mode: 'UNITS', station_ids: [], unit_ids: ['u3', 'u4'] })
  expect(body.expected_version).toBe(3)
})

const display: DisplayAccount = { display_account_id: 'd1', insurer_id: 'i1', name: '理赔中心大屏', login_name: 'ins_hall', status: 'ACTIVE', last_login_at: null, version: 2 }
async function openDisplays() {
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: '大屏幕账号' }))
}

it('新建大屏幕账号后只显示一次密码', async () => {
  serve()
  mutate.mockResolvedValue(display)
  await openDisplays()
  expect(await screen.findByText(/登录后一直保持登录（10 年）；只有重设密码、停用这个账号、停用这家保险公司时才会退出/)).toBeVisible()
  fireEvent.click(await screen.findByRole('button', { name: '新建大屏幕账号' }))
  const drawer = await screen.findByRole('dialog', { name: '新建大屏幕账号' })
  fireEvent.change(within(drawer).getByRole('textbox', { name: '名称' }), { target: { value: '理赔中心大屏' } })
  fireEvent.change(within(drawer).getByRole('textbox', { name: '登录账号' }), { target: { value: 'ins_hall' } })
  fireEvent.change(within(drawer).getByRole('textbox', { name: '密码' }), { target: { value: 'secret123' } })
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '新建' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/display-accounts', 'POST', { name: '理赔中心大屏', login_name: 'ins_hall', password: 'secret123' }, { idempotencyKey: expect.any(String) })
  expect(within(drawer).getByText('secret123')).toBeVisible()
  expect(within(drawer).getByText(/请记下来，之后看不到密码/)).toBeVisible()
  fireEvent.click(within(drawer).getByRole('button', { name: '完成' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(screen.queryByText('secret123')).not.toBeInTheDocument()
  expect(within(screen.getByRole('table', { name: '大屏幕账号' })).getByText('理赔中心大屏')).toBeVisible()
})

it('重设密码要确认，并提示屏幕会退出', async () => {
  serve([], [], [display])
  mutate.mockResolvedValue({ ...display, version: 3 })
  await openDisplays()
  fireEvent.click(await screen.findByRole('button', { name: '重设理赔中心大屏的密码' }))
  const dialog = await screen.findByRole('dialog', { name: '重设密码 · 理赔中心大屏' })
  expect(within(dialog).getByText('这台屏幕会退出登录，要用新密码重新登录。')).toBeVisible()
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(within(dialog).getByRole('textbox', { name: '新密码' }), { target: { value: 'newsecret9' } })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '重设密码' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/display-accounts/d1/password', 'POST', { password: 'newsecret9' }, { idempotencyKey: expect.any(String) })
})

it('停用大屏幕账号要第二次确认', async () => {
  serve([], [], [display])
  mutate.mockResolvedValue({ ...display, status: 'SUSPENDED', version: 3 })
  await openDisplays()
  fireEvent.click(await screen.findByRole('button', { name: '停用理赔中心大屏' }))
  expect(mutate).not.toHaveBeenCalled()
  const dialog = await screen.findByRole('alertdialog', { name: '停用 理赔中心大屏？' })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认停用' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1/display-accounts/d1', 'PATCH', { status: 'SUSPENDED', expected_version: 2 }, { idempotencyKey: expect.any(String) })
  const table = await screen.findByRole('table', { name: '大屏幕账号' })
  expect(await within(table).findByText('已停用')).toBeVisible()
})

it('列表卡片显示剩余天数，30 天内警示', async () => {
  serve([], [], [], [
    { ...insurer, next_expiry: '2026-12-30', next_expiry_in_days: 31 },
    { ...insurer, insurer_id: 'i2', name: '保险公司乙', next_expiry: '2026-12-29', next_expiry_in_days: 30 },
    { ...insurer, insurer_id: 'i3', name: '保险公司丙', next_expiry: null, next_expiry_in_days: null },
  ])
  render(<InsurersPage />)
  const far = await screen.findByText('最近到期 2026-12-30 · 还剩 31 天')
  const near = screen.getByText('最近到期 2026-12-29 · 还剩 30 天')
  expect(far).not.toHaveClass('is-warn')
  expect(near).toHaveClass('is-warn')
  expect(screen.getByText('没有生效中的授权')).toBeVisible()
})

it('停用保险公司要第二次确认，带 expected_version', async () => {
  serve()
  mutate.mockResolvedValue({ ...insurer, status: 'SUSPENDED', version: 2 })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('button', { name: '停用保险公司甲' }))
  expect(mutate).not.toHaveBeenCalled()
  const dialog = await screen.findByRole('alertdialog', { name: '停用 保险公司甲？' })
  expect(within(dialog).getByText('停用后，这家保险公司的人和大屏幕账号会立即退出，恢复后授权照旧。')).toBeVisible()
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确认停用' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i1', 'PATCH', { status: 'SUSPENDED', expected_version: 1 }, { idempotencyKey: expect.any(String) })
})

it('保险公司停用时提示大屏幕账号都不能登录，在用的账号写“暂不能登录”', async () => {
  serve([], [], [display, { ...display, display_account_id: 'd2', name: '前台屏', login_name: 'ins_desk', status: 'SUSPENDED' }], [{ ...insurer, status: 'SUSPENDED' }])
  await openDisplays()
  expect(await screen.findByText('保险公司已停用，这些大屏幕账号现在都不能登录。')).toBeVisible()
  const table = await screen.findByRole('table', { name: '大屏幕账号' })
  const rowOf = (name: string) => within(table).getByText(name).closest('tr') as HTMLElement
  expect(within(rowOf('理赔中心大屏')).getByText('暂不能登录')).toBeVisible()
  expect(within(rowOf('前台屏')).getByText('已停用')).toBeVisible()
  expect(within(table).queryByText('正常')).not.toBeInTheDocument()
})

it('停用 A 结果不确定后，停用 B 用的是不同的幂等键', async () => {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: [insurer, { ...insurer, insurer_id: 'i2', name: '保险公司乙' }] }
    if (/^\/insurers\/i[12]\/(grants|members|display-accounts)$/.test(path)) return { items: [] }
    if (/^\/insurers\/i[12]\/unit-matrix$/.test(path)) return { groups: [] }
    throw new Error(`unexpected ${path}`)
  })
  mutate.mockRejectedValueOnce(new Error('NETWORK')).mockResolvedValue({ ...insurer, insurer_id: 'i2', name: '保险公司乙', status: 'SUSPENDED', version: 2 })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('button', { name: '停用保险公司甲' }))
  await act(async () => { fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '确认停用' })) })
  fireEvent.click(within(screen.getByRole('alertdialog')).getByRole('button', { name: '取消' }))
  fireEvent.click(screen.getByRole('button', { name: /^保险公司乙/ }))
  fireEvent.click(await screen.findByRole('button', { name: '停用保险公司乙' }))
  await act(async () => { fireEvent.click(within(await screen.findByRole('alertdialog')).getByRole('button', { name: '确认停用' })) })
  expect(mutate).toHaveBeenCalledTimes(2)
  const [[pathA, , , optsA], [pathB, , , optsB]] = mutate.mock.calls
  expect([pathA, pathB]).toEqual(['/insurers/i1', '/insurers/i2'])
  expect(optsB.idempotencyKey).not.toBe(optsA.idempotencyKey)
})

/* ———————— AI 分析报告：保险期、报告标签 ———————— */

const sampleInsurer: Insurer = { ...insurer, insurer_id: 'i9', name: '示例保险公司' }
const sampleGrant: Grant = { ...grant, grant_id: 'g9', organization: { id: 'o9', name: '示例水产公司' }, scope: { mode: 'STATIONS', stations: [{ station_id: 's9', name: '示例基地' }], units: [] } }
const REPORT: AiReport = {
  report_id: 'r1', grant_id: 'g9', organization_name: '示例水产公司', station_name: '示例基地', kind: 'MONTH', index: 1,
  period_start: '2026-11-17', period_end: '2026-12-16', state: 'READY', latest_version: 1, generated_at: '2026-12-17T06:00:05+08:00',
  job_status: 'SUCCEEDED', job_error: null, has_company_version: true,
}
function serveAi(grants: Grant[], ai: AiReportList) {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: [sampleInsurer] }
    if (path === '/insurers/i9/grants') return { items: grants }
    if (path === '/insurers/i9/ai-reports') return structuredClone(ai)
    if (/^\/insurers\/i9\/(members|display-accounts)$/.test(path)) return { items: [] }
    throw new Error(`unexpected ${path}`)
  })
}
const aiGrant = (insured_from: string | null, insured_until: string | null) => ({ grant_id: 'g9', organization_name: '示例水产公司', insured_from, insured_until, status: 'ACTIVE' as const, valid_until: '2027-11-16' })

it('保险期和报告状态的文字', () => {
  expect(insuredText({ insured_from: '2026-11-17', insured_until: '2027-11-16' })).toBe('保险期 2026-11-17 至 2027-11-16')
  expect(insuredText({ insured_from: null, insured_until: null })).toBe('还没填保险期，不会出 AI 分析报告')
  expect(reportStateText({ state: 'READY' })).toBe('已生成')
  expect(reportStateText({ state: 'PENDING' })).toBe('生成中')
  expect(reportStateText({ state: 'EMPTY' })).toBe('本期没有数据，没有出报告')
  expect(reportStateText({ state: 'FAILED' })).toBe('没有生成成功')
  expect(reportPeriodText(REPORT)).toBe('2026-11-17 至 2026-12-16（保险期第 1 个月）')
  expect(reportPeriodText({ ...REPORT, kind: 'QUARTER', index: 2 })).toMatch(/（保险期第 2 个季度）$/)
})

it('提醒没填保险期的授权，并能填写', async () => {
  serveAi([sampleGrant], { grants: [aiGrant(null, null)], reports: [] })
  mutate.mockResolvedValue({ grant_id: 'g9', insured_from: '2026-11-17', insured_until: '2027-11-10' })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /示例水产公司/ })
  expect(await within(card).findByText('还没填保险期，不会出 AI 分析报告')).toBeVisible()
  fireEvent.click(within(card).getByRole('button', { name: '填写保险期' }))
  const dialog = await screen.findByRole('dialog', { name: '保险期 · 示例水产公司' })
  expect(within(dialog).getByText('每期报告在这一期结束后的第二天早上 6 点自动生成。')).toBeVisible()
  // 默认是授权的开始日和最后一天：结束日不早于授权到期日，要提醒
  expect(within(dialog).getByText(/授权到期后保险公司就看不到报告了/)).toBeVisible()
  fireEvent.change(within(dialog).getByLabelText(/保险开始日/), { target: { value: '2026-11-17' } })
  fireEvent.change(within(dialog).getByLabelText(/保险结束日/), { target: { value: '2027-11-10' } })
  expect(within(dialog).queryByText(/授权到期后保险公司就看不到报告了/)).not.toBeInTheDocument()
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i9/grants/g9/insured-period', 'PUT', { insured_from: '2026-11-17', insured_until: '2027-11-10' }, { idempotencyKey: expect.any(String) })
  expect(await within(card).findByText('保险期 2026-11-17 至 2027-11-10')).toBeVisible()
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('保险结束日早于开始日时不提交', async () => {
  serveAi([sampleGrant], { grants: [aiGrant('2026-11-17', '2027-11-16')], reports: [] })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /示例水产公司/ })
  expect(await within(card).findByText('保险期 2026-11-17 至 2027-11-16')).toBeVisible()
  fireEvent.click(within(card).getByRole('button', { name: '改保险期' }))
  const dialog = await screen.findByRole('dialog', { name: '保险期 · 示例水产公司' })
  fireEvent.change(within(dialog).getByLabelText(/保险结束日/), { target: { value: '2026-11-01' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '保存' }))
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('保险结束日不能早于开始日。')
  expect(mutate).not.toHaveBeenCalled()
})

it('授权没开“报告和检测资料”时提醒不会出报告', async () => {
  serveAi([{ ...sampleGrant, categories: ['PROFILE', 'READINGS'] }], { grants: [aiGrant('2026-11-17', '2027-11-16')], reports: [] })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /示例水产公司/ })
  expect(await within(card).findByText('没开‘报告和检测资料’，不会出 AI 分析报告')).toBeVisible()
})

it('报告标签列出各期状态，并能重新生成', async () => {
  serveAi([sampleGrant], { grants: [aiGrant('2026-11-17', '2027-11-16')], reports: [{ ...REPORT, report_id: 'r2', index: 2, period_start: '2026-12-17', period_end: '2027-01-16', state: 'EMPTY', latest_version: null, generated_at: null, has_company_version: false }, REPORT] })
  mutate.mockResolvedValue({ report_id: 'r2', state: 'PENDING' })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: 'AI 分析报告' }))
  const group = await screen.findByRole('region', { name: '示例水产公司 · 示例基地' })
  const table = within(group).getByRole('table')
  for (const title of ['报告期', '状态', '版本', '生成时间', '公司版', '操作']) expect(within(table).getByRole('columnheader', { name: title })).toBeVisible()
  expect(within(table).getByText('本期没有数据，没有出报告')).toBeVisible()
  expect(within(table).getByText('已生成')).toBeVisible()
  expect(within(table).getByText('第 1 版')).toBeVisible()
  fireEvent.click(within(table).getAllByRole('button', { name: '重新生成' })[0])
  const dialog = await screen.findByRole('alertdialog', { name: '重新生成这一期？' })
  expect(within(dialog).getByText('会生成新的一版，旧版保留。')).toBeVisible()
  expect(mutate).not.toHaveBeenCalled()
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确定' })) })
  expect(mutate).toHaveBeenCalledWith('/insurers/i9/ai-reports/r2/regenerate', 'POST', {}, { idempotencyKey: expect.any(String) })
  await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
})

it('这一期已经在生成时，重新生成给出中文提示', async () => {
  serveAi([sampleGrant], { grants: [aiGrant('2026-11-17', '2027-11-16')], reports: [REPORT] })
  mutate.mockRejectedValue(new AdminRequestError('CONFLICT', undefined, undefined, 409))
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: 'AI 分析报告' }))
  fireEvent.click(await screen.findByRole('button', { name: '重新生成' }))
  const dialog = await screen.findByRole('alertdialog')
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确定' })) })
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('现在不能这样操作，请刷新后再试。')
})

it('设保险期遇到 409：弹窗里显示中文，并重新读取授权和保险期', async () => {
  serveAi([sampleGrant], { grants: [aiGrant(null, null)], reports: [] })
  mutate.mockRejectedValue(new AdminRequestError('CONFLICT', undefined, undefined, 409))
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /示例水产公司/ })
  fireEvent.click(await within(card).findByRole('button', { name: '填写保险期' }))
  const dialog = await screen.findByRole('dialog', { name: '保险期 · 示例水产公司' })
  const reads = () => read.mock.calls.filter(([path]) => path === '/insurers/i9/ai-reports' || path === '/insurers/i9/grants').length
  const before = reads()
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '保存' })) })
  expect(await within(dialog).findByRole('alert')).toHaveTextContent('现在不能这样操作，请刷新后再试。')
  await waitFor(() => expect(reads()).toBeGreaterThanOrEqual(before + 2))
})

it('保险期读不到时显示“保险期没读到”，报告资料提醒照样显示', async () => {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: [sampleInsurer] }
    if (path === '/insurers/i9/grants') return { items: [{ ...sampleGrant, categories: ['PROFILE'] }] }
    throw new Error(`unexpected ${path}`)
  })
  render(<InsurersPage />)
  const card = await screen.findByRole('article', { name: /示例水产公司/ })
  expect(await within(card).findByText('保险期没读到')).toBeVisible()
  expect(within(card).getByText('没开‘报告和检测资料’，不会出 AI 分析报告')).toBeVisible()
})

it('重新生成后重新读取失败，旧表格上方提示没读到', async () => {
  serveAi([sampleGrant], { grants: [aiGrant('2026-11-17', '2027-11-16')], reports: [REPORT] })
  mutate.mockResolvedValue({ report_id: 'r1', state: 'PENDING' })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: 'AI 分析报告' }))
  fireEvent.click(await screen.findByRole('button', { name: '重新生成' }))
  const dialog = await screen.findByRole('alertdialog')
  read.mockImplementation(async () => { throw new AdminRequestError('ADMIN_HTTP_503', undefined, undefined, 503) })
  await act(async () => { fireEvent.click(within(dialog).getByRole('button', { name: '确定' })) })
  expect(await screen.findByText(/没读到最新状态/)).toBeVisible()
  expect(screen.getByText('生成中')).toBeVisible()
})

it('按塘看：摄像头照片只在地块上显示，塘上写“不适用”', () => {
  const all = BUILTIN_CATALOG.categories.map(item => item.code)
  render(<GrantMatrix catalog={BUILTIN_CATALOG} groups={[{ organization: { id: 'o1', name: '华海公司' }, station: { station_id: 's1', name: '示例基地' }, units: [
    { unit_id: 'u1', name: '1 号塘', unit_type: 'POND', active: all, pending: [], valid_until: '2027-11-16' },
    { unit_id: 'f1', name: '东 1 号地块', unit_type: 'FIELD', active: all, pending: [], valid_until: '2027-11-16' },
  ] }]} />)
  const pond = screen.getByRole('rowheader', { name: /1 号塘/ }).closest('tr')!
  const field = screen.getByRole('rowheader', { name: /东 1 号地块/ }).closest('tr')!
  expect(within(pond).queryByRole('img', { name: '摄像头照片：现在能看' })).toBeNull()
  expect(within(pond).getByText('摄像头照片：不适用')).toBeInTheDocument()
  expect(within(field).getByRole('img', { name: '摄像头照片：现在能看' })).toBeInTheDocument()
})

/* ———————— 条数很多 ———————— */

it('授权默认只看还有效的，到期和已收回的带数量、能切过去；全是历史时直接看得到', async () => {
  const many = Array.from({ length: 12 }, (_, i): Grant => ({ ...grant, grant_id: `g${i}`, organization: { id: `o${i}`, name: `养殖公司 ${i + 1}` } }))
  const old: Grant = { ...grant, grant_id: 'old', organization: { id: 'x', name: '老公司' }, state: 'REVOKED' }
  serve([...many, old])
  const page = render(<InsurersPage />)
  await waitFor(() => expect(screen.getAllByRole('article')).toHaveLength(10))
  // 收回的确认只跟着那一条，翻页不串
  fireEvent.click(within(screen.getAllByRole('article')[0]).getByRole('button', { name: '收回' }))
  fireEvent.click(screen.getByRole('button', { name: '第 2 页' }))
  expect(screen.getAllByRole('article')).toHaveLength(2)
  expect(screen.queryByRole('button', { name: '确认收回' })).toBeNull()
  fireEvent.change(screen.getByRole('searchbox', { name: '搜索授权' }), { target: { value: '老公司' } })
  expect(screen.queryByRole('article')).toBeNull()
  fireEvent.click(screen.getByRole('radio', { name: /到期 \/ 已收回.*1/ }))
  expect(screen.getByRole('article', { name: /老公司/ })).toBeVisible()
  page.unmount()
  serve([old], [], [], [{ ...insurer, insurer_id: 'i1' }])
  render(<InsurersPage />)
  expect(await screen.findByRole('article', { name: /老公司/ })).toBeVisible()
})

it('把过期的授权改回有效：说明换到了哪一边', async () => {
  const expired: Grant = { ...grant, grant_id: 'g9', organization: { id: 'o1', name: '华海公司' }, state: 'EXPIRED', expires_in_days: null }
  serve([{ ...grant, organization: { id: 'x', name: '别的公司' } }, expired])
  mutate.mockResolvedValue({ ...expired, state: 'ACTIVE', expires_in_days: 300, version: 4 })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('radio', { name: /到期 \/ 已收回/ }))
  fireEvent.click(within(screen.getByRole('article', { name: /华海公司/ })).getByRole('button', { name: '修改' }))
  const drawer = await screen.findByRole('dialog', { name: '修改授权 · 保险公司甲' })
  await within(drawer).findByRole('checkbox', { name: '3 号塘' })
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  expect(await screen.findByText('华海公司：授权已改好，现在在“还有效”里')).toBeVisible()
})

it('按塘看：同一个基地跨页时标题照样在', () => {
  const units = Array.from({ length: 25 }, (_, i) => ({ unit_id: `u${i}`, name: `${i + 1} 号塘`, unit_type: 'POND', active: ['PROFILE'], pending: [], valid_until: '2027-11-16' })).reverse()
  render(<GrantMatrix catalog={BUILTIN_CATALOG} groups={[{ organization: { id: 'o1', name: '华海公司' }, station: { station_id: 's1', name: '示例基地' }, units }]} />)
  fireEvent.click(screen.getByRole('button', { name: '第 2 页' }))
  expect(screen.getAllByRole('rowheader', { name: /号塘/ }).map(cell => cell.textContent!.split(' ')[0])).toEqual(['21', '22', '23', '24', '25'])
  expect(screen.getByText('华海公司 › 示例基地')).toBeVisible()
})

it('授权的塘多时先写每个基地几个，点开看名称，按数字大小排', async () => {
  const units = [11, 2, 1, ...Array.from({ length: 11 }, (_, i) => i + 20)].map(n => ({ unit_id: `u${n}`, name: `${n}号塘`, unit_type: 'POND' as const, station_id: 's1', station_name: '示例基地' }))
  serve([{ ...grant, scope: { mode: 'UNITS', stations: [], units } }])
  render(<InsurersPage />)
  const card = within(await screen.findByRole('article', { name: /华海公司/ }))
  expect(card.getByText('示例基地 14 个')).toBeVisible()
  expect(card.queryByText(/2号塘/)).toBeNull()
  fireEvent.click(card.getByRole('button', { name: '看名称' }))
  expect(card.getByText(/^1号塘、2号塘、11号塘、20号塘/)).toBeVisible()
  fireEvent.click(card.getByRole('button', { name: '收起' }))
  expect(card.queryByText(/2号塘/)).toBeNull()
})

it('AI 分析报告：每个基地先露最近 3 期，能展开、能只看失败的', async () => {
  const reports = Array.from({ length: 6 }, (_, i): AiReport => ({ ...REPORT, report_id: `r${i}`, index: i + 1, period_start: `2026-0${i + 1}-01`, state: i === 0 ? 'FAILED' : 'READY' }))
  serveAi([sampleGrant], { grants: [], reports })
  render(<InsurersPage />)
  fireEvent.click(await screen.findByRole('tab', { name: 'AI 分析报告' }))
  const group = within(await screen.findByRole('region', { name: '示例水产公司 · 示例基地' }))
  const periods = () => group.getAllByText(/保险期第/).map(item => Number(/第 (\d+)/.exec(item.textContent!)![1]))
  expect(periods()).toEqual([6, 5, 4])
  fireEvent.click(group.getByRole('button', { name: '展开全部（6 期）' }))
  expect(periods()).toEqual([6, 5, 4, 3, 2, 1])
  fireEvent.click(screen.getByRole('radio', { name: /失败/ }))
  expect(periods()).toEqual([1])
})
