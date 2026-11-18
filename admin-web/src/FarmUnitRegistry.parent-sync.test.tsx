import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = '10000000-0000-4000-8000-000000000091'
const station = { station_id: 'station-sync', name: '同步验收基地' }
const group = { group_id: 'group-sync', station_id: station.station_id, name: '同步验收组', status: 'ACTIVE', version: 1 }
const pond = (n: number) => ({ unit_id: `pond-${n}`, station_id: station.station_id, group_id: group.group_id, unit_type: 'POND', code: `00${n}`, name: `${n}号塘`, area_value: '10', area_unit: '亩', status: 'ACTIVE', version: 1 })
const response = (data: unknown, status = 200) => new Response(JSON.stringify({ data }), { status, headers: { 'Content-Type': 'application/json' } })
afterEach(() => vi.unstubAllGlobals())

it.each(['immediate', 'delayed', 'reload_failure', 'unknown_receipt'] as const)('确认保存后只用重新鉴权目录，场景=%s', async scenario => {
  let units = [pond(1), pond(2), pond(3)], bootstrapReads = 0
  let releaseBootstrap: (() => void) | undefined
  const writes: Array<Record<string, unknown>> = []
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const path = String(input), method = init.method ?? 'GET'
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fixture-csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '同步验收公司' }], has_more: false })
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'fixture-context' })
    if (path.includes('/organizations/') && path.endsWith('/bootstrap')) {
      bootstrapReads++
      const value = response({ organization: { organization_id: company, name: '同步验收公司' }, member: { user_id: 'owner', role_code: 'COMPANY_ADMIN', scope_mode: 'ALL', is_reviewer: false, permissions: ['structure.unit.read', 'structure.unit.create', 'structure.unit.update', 'production.read', 'production.stock'] }, stations: [station], groups: [group], units, species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: { counting: false, photo_upload: false, iot_read: false }, business_timezones: {} })
      if (scenario === 'delayed' && bootstrapReads === 2) return new Promise<Response>(resolve => { releaseBootstrap = () => resolve(value) })
      if (scenario === 'reload_failure' && bootstrapReads === 2) throw new TypeError('本地注入目录读取断网')
      return value
    }
    if (path.endsWith('/pond-maps/options')) return response({ stations: [station], groups: [group] })
    if (path.endsWith('/units') && method === 'POST') {
      const body = JSON.parse(String(init.body)) as Record<string, unknown>
      writes.push(body)
      if (writes.length === 1) units = [...units, { ...pond(4), ...body, name: '新建四号塘' }]
      if (scenario === 'unknown_receipt' && writes.length === 1) throw new TypeError('本地注入已保存但回包丢失')
      return response({ ...units.at(-1), replayed: writes.length > 1 }, writes.length === 1 ? 201 : 200)
    }
    if (path.includes('/units?')) return response({ items: units, has_more: false })
    if (path.endsWith('/overview-settings')) return response({ version: 0, metric_codes: [41206], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }] })
    return response({ items: [], has_more: false })
  }))
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '同步验收公司' })
  fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '基地与生产单元' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '新增塘' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '新增塘' }))
  for (const [label, value] of [['塘号', '004'], ['塘名称', '新建四号塘'], ['塘面积', '12'], ['塘面积单位', '亩'], ['塘所属管理组', group.group_id]]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: '确认新增塘' }))
  await waitFor(() => expect(writes).toHaveLength(1))

  if (scenario === 'unknown_receipt') {
    await screen.findByRole('button', { name: '继续确认原请求' })
    expect(bootstrapReads).toBe(1)
    expect(screen.getByLabelText('塘号')).toHaveValue('004')
    expect(screen.getByLabelText('塘名称')).toHaveValue('新建四号塘')
    expect(screen.getByLabelText('塘面积')).toHaveValue('12')
    expect(screen.getByLabelText('当前公司')).toHaveValue(company)
    expect(screen.getByRole('button', { name: '批次与作业' })).toBeDisabled()
    expect(screen.queryByText(/正在更新资料/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '继续确认原请求' }))
    await waitFor(() => expect(writes).toHaveLength(2))
    expect(writes[1]).toEqual(writes[0])
  }
  if (scenario === 'delayed') {
    await waitFor(() => expect(releaseBootstrap).toBeTypeOf('function'))
    expect(screen.getByLabelText('当前公司')).toHaveValue(company)
    expect(screen.queryByRole('button', { name: '批次与作业' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: '记录生产作业' })).not.toBeInTheDocument()
    await act(async () => releaseBootstrap!())
  }
  if (scenario === 'reload_failure') {
    expect(await screen.findByRole('alert')).toBeVisible()
    expect(screen.getByLabelText('当前公司')).toHaveValue(company)
    expect(screen.queryByRole('button', { name: '批次与作业' })).not.toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('button', { name: '刷新工作台' })).toBeEnabled())
    fireEvent.click(screen.getByRole('button', { name: '刷新工作台' }))
  }
  await waitFor(() => expect(screen.getByRole('button', { name: '批次与作业' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '批次与作业' }))
  fireEvent.click(screen.getByRole('button', { name: '记录生产作业' }))
  const dialog = within(screen.getByRole('dialog', { name: '记录生产作业' }))
  expect(await dialog.findByRole('option', { name: /新建四号塘/ })).toHaveValue('pond-4')
  fireEvent.change(dialog.getByLabelText('生产单元'), { target: { value: 'pond-4' } })
  expect(dialog.getByLabelText('生产单元')).toHaveValue('pond-4')
  expect(bootstrapReads).toBeGreaterThan(1)
  expect(writes).toHaveLength(scenario === 'unknown_receipt' ? 2 : 1)
  expect(units).toHaveLength(4)
  if (scenario === 'reload_failure') expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
