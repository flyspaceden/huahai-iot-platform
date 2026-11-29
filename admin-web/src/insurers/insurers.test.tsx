// 保险公司页面：权限包说明、默认有效期、新建授权提交的字段、没选塘不能保存、收回两次确认、添加人员失败的中文提示。
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { AdminRequestError } from '../api/http'
import InsurersPage from './InsurersPage'
import { BUILTIN_CATALOG, type Grant, type GrantOptions, type Insurer, type Member } from './insurers.api'
import { defaultValidUntil, grantStateLabel, presetLabel } from './model'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))

const insurer: Insurer = { insurer_id: 'i1', name: '保险公司甲', status: 'ACTIVE', note: '', version: 1, member_count: 0, grant_count: 1, unit_count: 2, next_expiry: '2027-11-16' }
const options: GrantOptions = {
  organization: { id: 'o1', name: '华海公司' },
  stations: [{ station_id: 's1', name: '永兴基地', units: [
    { unit_id: 'u1', name: '1 号塘', code: 'P1', unit_type: 'POND' }, { unit_id: 'u2', name: '2 号塘', code: 'P2', unit_type: 'POND' },
    { unit_id: 'u3', name: '3 号塘', code: 'P3', unit_type: 'POND' }, { unit_id: 'u4', name: '4 号塘', code: 'P4', unit_type: 'POND' },
  ] }],
}
const grant: Grant = {
  grant_id: 'g1', organization: { id: 'o1', name: '华海公司' },
  scope: { mode: 'UNITS', stations: [], units: [
    { unit_id: 'u3', name: '3 号塘', unit_type: 'POND', station_id: 's1', station_name: '永兴基地' },
    { unit_id: 'u4', name: '4 号塘', unit_type: 'POND', station_id: 's1', station_name: '永兴基地' },
  ] },
  categories: BUILTIN_CATALOG.categories.map(item => item.code), valid_from: '2026-11-17', valid_until: '2027-11-16',
  state: 'ACTIVE', expires_in_days: 352, note: '对虾养殖险', version: 3,
}

function serve(grants: Grant[] = [], members: Member[] = []) {
  read.mockImplementation(async (path: string) => {
    if (path === '/insurers/catalog') return BUILTIN_CATALOG
    if (path === '/insurers') return { items: [insurer] }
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
  expect(presetLabel(BUILTIN_CATALOG.categories.map(item => item.code).filter(code => code !== 'RECORDS'), BUILTIN_CATALOG)).toBe('全部可看，去掉：养殖记录')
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
  expect(within(drawer).getByText(/保险公司甲 可以看 华海公司 的 永兴基地：3 号塘、4 号塘；数据：承保核验，另加：预警；/)).toBeVisible()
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
  expect(within(drawer).getByText('请先勾选要给看的基地或塘。')).toBeVisible()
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

const stale: Grant = { ...grant, scope: { ...grant.scope, units: [...grant.scope.units, { unit_id: 'u9', name: '9 号塘', unit_type: 'POND', station_id: 's1', station_name: '永兴基地' }] } }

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
  expect(within(drawer).getByText(/永兴基地：3 号塘、4 号塘、9 号塘（已停用）；/)).toBeVisible()
  fireEvent.click(stopped)
  expect(within(drawer).getByText(/永兴基地：3 号塘、4 号塘；/)).toBeVisible()
  await act(async () => { fireEvent.click(within(drawer).getByRole('button', { name: '保存授权' })) })
  const [path, method, body] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/insurers/i1/grants/g1', 'PATCH'])
  expect(body.scope).toEqual({ mode: 'UNITS', station_ids: [], unit_ids: ['u3', 'u4'] })
  expect(body.expected_version).toBe(3)
})
