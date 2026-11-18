import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import simulatedResponse from './test/fixtures/material-destination-simulated.json'

const company = 'destination-company', sample = simulatedResponse.data.items[0]
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
const page = (items: unknown[]) => response({ items, has_more: false, next_cursor: null })
afterEach(() => { cleanup(); vi.unstubAllGlobals(); sessionStorage.clear() })

async function showDestinations(items: Record<string, unknown>[]) {
  sessionStorage.clear()
  const paths: string[] = []
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    paths.push(path)
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'test' })
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'test' })
    expect(init.method ?? 'GET').toBe('GET')
    if (path.split('?')[0].endsWith('/me/companies')) return page([{ organization_id: company, name: '模拟公司' }])
    if (path.endsWith('/bootstrap')) return response({ organization: { organization_id: company, name: '模拟公司' }, member: { user_id: 'reader', role_code: 'FARMER', permissions: ['inventory.read'] }, stations: [], groups: [{ group_id: sample.group_id, name: '第一组' }], units: [{ unit_id: sample.units[0].unit_id, name: '甲塘' }, { unit_id: sample.units[1].unit_id, name: '乙塘' }], feed_lots: [], feed_products: [], warehouses: [], species: [], capabilities: {}, business_timezones: {} })
    if (path.split('?')[0].endsWith('/material-destination-summary')) return page(items)
    return page([])
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '模拟公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '饲料与仓库' }))
  fireEvent.click(screen.getByRole('button', { name: '领用去向' }))
  const table = await screen.findByRole('table', { name: '领用去向' })
  return { table: within(table), paths }
}

it('实际模拟响应按第一组展示汇总，详情保留两塘原始数值并使用中文字段', async () => {
  const { table, paths } = await showDestinations([sample])
  expect(sample.units[0].used_kg).toBe('30.000')
  expect(await table.findByRole('cell', { name: '第一组' })).toBeVisible()
  expect(table.getByRole('columnheader', { name: '领用位置' })).toBeVisible()
  expect(table.queryByRole('columnheader', { name: '生产单元' })).not.toBeInTheDocument()
  expect(table.getAllByRole('row')).toHaveLength(2)
  for (const amount of ['100', '50', '10', '40', '0.000']) expect(table.getByRole('cell', { name: amount })).toBeVisible()
  fireEvent.click(table.getByRole('button', { name: '查看详情' }))
  const detail = within(screen.getByRole('dialog', { name: '领用来源与投喂、退料去向' }))
  const unitRows = detail.getByText('各塘明细').nextElementSibling!.querySelectorAll(':scope > ol > li')
  expect(unitRows).toHaveLength(2)
  const first = within(unitRows[0] as HTMLElement), second = within(unitRows[1] as HTMLElement)
  expect(first.getByText('甲塘')).toBeVisible()
  expect(first.getByText('已接收（公斤）')).toBeVisible()
  for (const amount of ['60.000', '30', '10', '20']) expect(first.getByText(amount)).toBeVisible()
  expect(second.getByText('乙塘')).toBeVisible()
  expect(second.getByText('40.000')).toBeVisible()
  expect(second.getAllByText('20')).toHaveLength(2)
  for (const unit of [first, second]) expect(unit.queryByText('100.000')).not.toBeInTheDocument()
  expect(detail.queryByText('units')).not.toBeInTheDocument()
  expect(detail.queryByText('received_kg')).not.toBeInTheDocument()
  expect(paths.filter(path => path.split('?')[0].endsWith('/material-destination-summary'))).toHaveLength(1)
  expect(paths.some(path => /\/groups\/|\/units\//.test(path))).toBe(false)
})

it.each([
  [{ group_id: sample.group_id, unit_id: null, group_name: '响应里的组名' }, '响应里的组名'],
  [{ group_id: null, unit_id: sample.units[0].unit_id, unit_name: '响应里的塘名' }, '响应里的塘名'],
  [{ group_id: null, unit_id: sample.units[0].unit_id }, '甲塘'],
  [{ group_id: 'unknown-group', unit_id: null }, '领用位置未提供'],
])('名称优先使用响应明文，再用授权目录；缺失不猜测：%j', async (row, expected) => {
  const { table } = await showDestinations([{ ...sample, ...row }])
  expect(await table.findByRole('cell', { name: expected })).toBeVisible()
  if (expected === '领用位置未提供') expect(table.queryByText('unknown-group')).not.toBeInTheDocument()
})
