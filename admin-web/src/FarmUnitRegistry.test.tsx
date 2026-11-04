import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmUnitRegistry from './FarmUnitRegistry'
import { FarmRequestError, type FarmClient } from './api/farm'

const unit = { unit_id: 'pond-a', station_id: 'base', group_id: 'group', unit_type: 'POND', code: '0034', name: '0034号塘', area_value: '24.000' as string | null, area_unit: '亩' as string | null, status: 'ACTIVE', version: 1 }
const permissions = ['structure.unit.read', 'structure.unit.create', 'structure.unit.update']
function fixture(custom?: (path: string, method: string, body?: Record<string, unknown>) => unknown, original = unit) {
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const value = custom?.(path, method, body); if (value !== undefined) return value
    if (path.endsWith('/pond-maps/options')) return { stations: [{ station_id: 'base', name: '青禾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }] }
    if (path.endsWith('/units?limit=50')) return { items: [original, { ...original, unit_id: 'coop', unit_type: 'COOP', name: '鸡舍' }], has_more: false, next_cursor: null }
    if (path.endsWith('/units/pond-a') && method === 'GET') return original
    if (path.endsWith('/profile-history')) return { items: [], has_more: false, next_cursor: null }
    throw new Error('unexpected ' + path)
  })
  return { request, client: { request, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
async function open() { fireEvent.click(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 24.000 亩 在用' })); await screen.findByRole('heading', { name: '0034 · 在用' }) }
const change = (name: string, value: string) => fireEvent.change(screen.getByLabelText(name), { target: { value } })

it('静态只读查看不访问生产，写入口和非塘对象不显示', async () => {
  const h = fixture(); render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.read']} />); await open()
  expect(screen.queryByRole('button', { name: '新增塘' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '保存塘档案' })).not.toBeInTheDocument()
  expect(screen.getByLabelText('塘号')).toBeDisabled()
  expect(screen.queryByRole('button', { name: /鸡舍/ })).not.toBeInTheDocument()
  expect(h.request.mock.calls.some(([path]) => /workspace|cycles|telemetry/.test(path))).toBe(false)
})
it('独立新增权限选择授权父级并保留前导零', async () => {
  const h = fixture((path, method, body) => path.endsWith('/units') && method === 'POST' ? { ...unit, ...body, unit_id: 'new-pond' } : undefined)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.create']} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  change('塘号', '0009'); change('塘面积', '18'); change('塘面积单位', '亩'); change('塘所属管理组', 'group')
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  await waitFor(() => expect(h.request).toHaveBeenCalledWith('/organizations/A/units', 'POST', expect.objectContaining({ code: '0009', name: '0009号塘', area_value: '18', area_unit: '亩', unit_type: 'POND', group_id: 'group' })))
  expect(h.request.mock.calls.some(([path]) => path.includes('/units?'))).toBe(false)
})
it('仅改面积只提交面积配对、原因与版本，不提交其它旧值', async () => {
  const h = fixture((_, method, body) => method === 'PATCH' ? { ...unit, ...body, version: 2 } : undefined)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await waitFor(() => expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(true))
  const body = h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]
  expect(body).toMatchObject({ expected_version: 1, area_value: '28', area_unit: '亩', reason: '核对面积' })
  for (const key of ['code', 'name', 'status']) expect(body).not.toHaveProperty(key)
})
it('409重读仅保留真实dirty字段，不借新CAS覆盖别人改过的编号名称', async () => {
  let gets = 0, patches = 0
  const h = fixture((path, method, body) => {
    if (path.endsWith('/units/pond-a') && method === 'GET') return ++gets === 1 ? unit : { ...unit, code: '0099', name: '已更名塘', version: 2 }
    if (method === 'PATCH') { if (++patches === 1) throw new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409); return { ...unit, code: '0099', name: '已更名塘', ...body, version: 3 } }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', '28'); change('塘档案修改原因', '核对面积'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByRole('alert'); fireEvent.click(screen.getByRole('button', { name: '重新读取档案' }))
  await waitFor(() => expect(screen.getByLabelText('塘号')).toHaveValue('0099'))
  expect(screen.getByLabelText('塘名称')).toHaveValue('已更名塘'); expect(screen.getByLabelText('塘面积')).toHaveValue('28')
  fireEvent.click(screen.getByRole('button', { name: '保存塘档案' })); await waitFor(() => expect(patches).toBe(2))
  const body = h.request.mock.calls.filter(([, method]) => method === 'PATCH')[1][2]
  expect(body).toMatchObject({ expected_version: 2, area_value: '28' }); expect(body).not.toHaveProperty('code'); expect(body).not.toHaveProperty('name')
})
it('旧缺面积塘也可status-only停用，保原ID并提供恢复', async () => {
  const original = { ...unit, area_value: null, area_unit: null }
  const h = fixture((_, method, body) => method === 'PATCH' ? { ...original, ...body, version: 2 } : undefined, original)
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />)
  fireEvent.click(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 面积未填写 在用' })); await screen.findByRole('heading', { name: '0034 · 在用' })
  change('塘档案修改原因', '暂停使用'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  expect(await screen.findByRole('button', { name: '恢复塘' })).toBeEnabled()
  const body = h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]
  expect(body).toMatchObject({ expected_version: 1, status: 'INACTIVE' }); expect(body).not.toHaveProperty('area_value'); expect(body).not.toHaveProperty('code')
  expect(screen.getByText('塘已停用，历史与关联保留。')).toBeVisible()
})
it('读取期间禁写，读取完成后才使用其新版本保存', async () => {
  let done!: (value: unknown) => void, gets = 0
  const h = fixture((path, method, body) => {
    if (path.endsWith('/units/pond-a') && method === 'GET') return ++gets === 1 ? unit : new Promise(resolve => { done = resolve })
    if (method === 'PATCH') return { ...unit, ...body, version: 3 }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  fireEvent.click(screen.getByRole('button', { name: '重新读取档案' }))
  expect(screen.getByRole('button', { name: '保存塘档案' })).toBeDisabled(); expect(screen.getByRole('button', { name: '停用塘' })).toBeDisabled()
  await act(async () => done({ ...unit, version: 2 }))
  change('塘面积', '28'); change('塘档案修改原因', '新核对'); fireEvent.click(screen.getByRole('button', { name: '保存塘档案' }))
  await screen.findByText('塘档案已保存。')
  expect(h.request.mock.calls.find(([, method]) => method === 'PATCH')![2]).toMatchObject({ expected_version: 2 })
})
it('网络不明重试相同命令，撤权后清除读副本与所有写入口', async () => {
  let attempts = 0
  const h = fixture((_, method) => { if (method === 'PATCH') { attempts++; throw new FarmRequestError(attempts === 1 ? 'NETWORK_UNAVAILABLE' : 'SCOPE_FORBIDDEN', attempts === 1 ? '网络中断' : '权限已撤销', attempts === 1 ? undefined : 403) } })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘档案修改原因', '暂停使用'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  fireEvent.click(await screen.findByRole('button', { name: '继续确认原请求' })); await waitFor(() => expect(screen.queryByLabelText('塘号')).not.toBeInTheDocument())
  const calls = h.request.mock.calls.filter(([, method]) => method === 'PATCH'); expect(calls[0][2]).toEqual(calls[1][2])
  expect(screen.queryByRole('button', { name: '新增塘' })).not.toBeInTheDocument()
})
it('有未保存元数据时停用不能静默丢弃，明确放弃后恢复原草稿', async () => {
  const h = fixture(); render(<FarmUnitRegistry client={h.client} company="A" permissions={permissions} />); await open()
  change('塘面积', '30'); fireEvent.click(screen.getByRole('button', { name: '停用塘' }))
  expect(screen.getByRole('alert')).toHaveTextContent('先保存或放弃'); expect(screen.getByLabelText('塘面积')).toHaveValue('30')
  expect(h.request.mock.calls.some(([, method]) => method === 'PATCH')).toBe(false)
  fireEvent.click(screen.getByRole('button', { name: '放弃未保存修改' })); expect(screen.getByLabelText('塘面积')).toHaveValue('24.000')
})
it('不同基地的同号塘展示完整归属并可按基地查找，不读取生产资料', async () => {
  const h = fixture(path => {
    if (path.endsWith('/pond-maps/options')) return { stations: [{ station_id: 'base', name: '青禾基地' }, { station_id: 'base-b', name: '江湾基地' }], groups: [{ group_id: 'group', station_id: 'base', name: '一组' }, { group_id: 'group-b', station_id: 'base-b', name: '二组' }] }
    if (path.endsWith('/units?limit=50')) return { items: [unit, { ...unit, unit_id: 'pond-b', station_id: 'base-b', group_id: 'group-b' }], has_more: false, next_cursor: null }
  })
  render(<FarmUnitRegistry client={h.client} company="A" permissions={['structure.unit.read']} />)
  expect(await screen.findByRole('button', { name: '0034 青禾基地 / 一组 24.000 亩 在用' })).toBeVisible()
  expect(screen.getByRole('button', { name: '0034 江湾基地 / 二组 24.000 亩 在用' })).toBeVisible()
  change('搜索塘档案', '江湾')
  expect(screen.queryByRole('button', { name: /0034 青禾基地/ })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /0034 江湾基地/ })).toBeVisible()
  expect(h.request.mock.calls.some(([path]) => /workspace|cycles|telemetry/.test(path))).toBe(false)
})
