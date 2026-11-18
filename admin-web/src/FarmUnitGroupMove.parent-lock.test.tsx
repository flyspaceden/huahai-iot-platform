import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = '10000000-0000-4000-8000-000000000094'
const groups = [{ group_id: 'old-group', station_id: 'station-a', name: '原管理组' }, { group_id: 'new-group', station_id: 'station-a', name: '目标管理组' }]
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => vi.unstubAllGlobals())

it('调组草稿可明确放弃；回包丢失时外层及关闭持续锁定，原命令确认后解锁', async () => {
  let unit = { unit_id: 'pond-a', station_id: 'station-a', group_id: 'old-group', unit_type: 'POND', name: '调组验收塘', code: '0001', area_value: '10', area_unit: '亩', version: 1, status: 'ACTIVE' }
  const writes: Array<Record<string, unknown>> = []
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const path = String(input), method = init.method ?? 'GET'
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fixture-csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '调组验收公司' }], has_more: false })
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'fixture-context' })
    if (path.endsWith('/bootstrap')) return response({ organization: { organization_id: company, name: '调组验收公司' }, member: { user_id: 'owner', role_code: 'FARMER', is_company_permission_owner: true, permissions: ['structure.unit.read', 'structure.unit.move_group'] }, stations: [{ station_id: 'station-a', name: '验收基地' }], groups, units: [unit], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
    if (path.endsWith('/group-moves') && method === 'POST') {
      writes.push(JSON.parse(String(init.body)))
      if (writes.length === 1) { unit = { ...unit, group_id: 'new-group', version: 2 }; throw new TypeError('已保存但回包丢失') }
      return response({ unit, change: { from_group_id: 'old-group', to_group_id: 'new-group' }, replayed: true })
    }
    if (path.includes('/units?')) return response({ items: [unit], has_more: false })
    return response({ items: [], has_more: false })
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '调组验收公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '基地与生产单元' }))
  fireEvent.click(screen.getByRole('button', { name: '调整管理组' }))
  const draft = () => within(screen.getByRole('dialog', { name: '调整所属管理组' }))
  const fill = () => { fireEvent.change(draft().getByLabelText('目标管理组'), { target: { value: 'new-group' } }); fireEvent.change(draft().getByLabelText('调整原因'), { target: { value: '本地分工调整' } }) }
  fill()
  await waitFor(() => expect(screen.getByLabelText('当前公司')).toBeDisabled())
  expect(draft().getByRole('button', { name: '关闭编辑' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '公司与成员' })).toBeDisabled()
  fireEvent.click(draft().getByRole('button', { name: '重新读取单元' }))
  await waitFor(() => expect(screen.getByLabelText('当前公司')).toBeEnabled())
  expect(writes).toHaveLength(0)
  fireEvent.click(screen.getByRole('button', { name: '调整管理组' })); fill()
  fireEvent.click(draft().getByRole('button', { name: '确认调整管理组' }))
  await screen.findByRole('button', { name: '用原操作重试调整' })
  expect(screen.getByLabelText('当前公司')).toBeDisabled()
  expect(draft().getByRole('button', { name: '关闭编辑' })).toBeDisabled()
  expect(draft().getByRole('button', { name: '重新读取单元' })).toBeDisabled()
  fireEvent.click(draft().getByRole('button', { name: '用原操作重试调整' }))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '调整所属管理组' })).not.toBeInTheDocument())
  await waitFor(() => expect(screen.getByLabelText('当前公司')).toBeEnabled())
  expect(writes).toHaveLength(2); expect(writes[0]).toEqual(writes[1])
  expect(unit.version).toBe(2)
  expect(screen.getByLabelText('当前公司')).toHaveValue(company)
})


