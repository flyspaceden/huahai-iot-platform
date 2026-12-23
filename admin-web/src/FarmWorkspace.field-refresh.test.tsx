import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { openCompany } from './test/farmCompany'

const company = '10000000-0000-4000-8000-000000000094'
const station = { station_id: 'base', name: '示例基地' }
const group = { group_id: 'group', station_id: 'base', name: '一组', status: 'ACTIVE', version: 1 }
const unit = (id: string, name: string, type = 'POND') => ({ unit_id: id, station_id: 'base', group_id: 'group', unit_type: type, name, code: id, status: 'ACTIVE', version: 1, area_value: null, area_unit: null })
const response = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[] = []) => response({ items, has_more: false })

afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })
beforeEach(() => sessionStorage.clear())

it('新建地块后刷新 bootstrap.units：下方单元列表出现新地块，地块面板不重挂、提示还在', async () => {
  let units = [unit('a', '甲塘')], bootstrapReads = 0
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const clean = String(input).split('?')[0], method = init.method ?? 'GET'
    if (clean.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'synthetic-only' })
    if (clean.endsWith('/me/companies')) return page([{ organization_id: company, name: '示例公司' }])
    if (clean.endsWith('/auth/company-context')) return response({ access_token: 'synthetic-only' })
    if (clean.endsWith('/bootstrap')) {
      bootstrapReads++
      return response({ organization: { organization_id: company, name: '示例公司' }, member: { user_id: 'owner', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL', is_reviewer: false, permissions: ['structure.unit.read', 'structure.unit.create', 'structure.unit.update'] }, stations: [station], groups: [group], units, species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: { pond_maps: false, counting: false, photo_upload: false, iot_read: false }, business_timezones: { base: 'Asia/Shanghai' } })
    }
    if (clean.endsWith('/pond-maps/options')) return response({ stations: [station], groups: [group] })
    if (clean.endsWith('/crops')) return response({ items: [{ code: 'lychee', name: '荔枝' }] })
    if (clean.endsWith('/units') && method === 'POST') { const created = unit('f1', '荔枝一区', 'FIELD'); units = [...units, created]; return response(created) }
    if (clean.endsWith('/units/f1/field-profile') && method === 'PUT') return response({ unit_id: 'f1', crop_code: 'lychee', crop_name: '荔枝', crop_status: 'ACTIVE', soil_texture: null, field_capacity_pct: null, version: 1 })
    if (clean.endsWith('/units') && method === 'GET') return page(units)
    return page()
  }))
  render(<FarmWorkspace />)
  openCompany(company)
  fireEvent.click(await screen.findByRole('button', { name: '高级：分组与采样位置' }))
  fireEvent.click(await screen.findByRole('button', { name: '地块' }))
  const panel = await screen.findByRole('region', { name: '地块' })
  fireEvent.click(within(panel).getByRole('button', { name: '新建地块' }))
  fireEvent.change(within(panel).getByLabelText('地块名称'), { target: { value: '荔枝一区' } })
  fireEvent.change(within(panel).getByLabelText('管理组'), { target: { value: 'group' } })
  await waitFor(() => expect(within(panel).getByRole('option', { name: '荔枝' })).toBeInTheDocument())
  fireEvent.change(within(panel).getByLabelText('作物'), { target: { value: 'lychee' } })
  const reads = bootstrapReads
  fireEvent.click(within(panel).getByRole('button', { name: '保存' }))
  expect(await within(panel).findByText('地块已建好。')).toBeInTheDocument()
  await waitFor(() => expect(bootstrapReads).toBe(reads + 1))
  // 另一个标签“管理组与采样位置”里也有了新地块
  fireEvent.click(screen.getByRole('button', { name: '管理组与采样位置' }))
  const list = within(document.getElementById(company + '-structure-view-groups')!)
  await waitFor(() => expect(list.getByText('荔枝一区').closest('li')).toHaveTextContent('示例基地 / 一组'))
  fireEvent.click(screen.getByRole('button', { name: '地块' }))
  // 同一个地块面板（没有重挂），刚才的提示还在
  expect(screen.getByRole('region', { name: '地块' })).toBe(panel)
  expect(within(panel).getByText('地块已建好。')).toBeInTheDocument()
})
