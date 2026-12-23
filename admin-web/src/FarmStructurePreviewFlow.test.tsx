import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { openCompany, openedCompany } from './test/farmCompany'

const company = '10000000-0000-4000-8000-000000000093'
const station = { station_id: 'station-preview', name: '预览验收基地' }
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
afterEach(() => { vi.unstubAllGlobals(); window.history.replaceState(null, '', '/') })

it('应用回执含preview_id也退出预览，等待重新读取目录后使用新增管理组', async () => {
  const group = { group_id: 'group-preview', station_id: station.station_id, name: '预览新增甲组', status: 'ACTIVE', version: 1 }
  let applied = false, releaseBootstrap: (() => void) | undefined
  const writes: Array<{ path: string; body: Record<string, unknown> }> = []
  sessionStorage.clear()
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const path = String(input), method = init.method ?? 'GET'
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fixture-csrf' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '预览验收公司' }], has_more: false })
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'fixture-context' })
    if (path.endsWith('/bootstrap')) {
      const result = response({ organization: { organization_id: company, name: '预览验收公司' }, member: { user_id: 'owner', role_code: 'FARMER', is_company_permission_owner: true, permissions: ['structure.group.read', 'structure.group.create', 'structure.unit.read', 'structure.unit.create'] }, stations: [station], groups: applied ? [group] : [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
      return applied ? new Promise<Response>(resolve => { releaseBootstrap = () => resolve(result) }) : result
    }
    if (path.endsWith('/structure/preview') && method === 'POST') {
      writes.push({ path, body: JSON.parse(String(init.body)) })
      return response({ preview_id: 'preview-new', version: 1, expires_at: '2026-11-08T12:30:00Z', additions: { groups: [group], units: [] }, updates: [], deletions: [], plan_hash: 'a'.repeat(64) })
    }
    if (path.endsWith('/structure/apply') && method === 'POST') {
      writes.push({ path, body: JSON.parse(String(init.body)) }); applied = true
      return response({ preview_id: 'preview-new', version: 2, state: 'APPLIED', groups: [group], units: [], receipt_id: 'apply-receipt', replayed: false })
    }
    return response({ items: [], has_more: false })
  }))
  render(<FarmWorkspace />)
  openCompany(company)
  fireEvent.click(await screen.findByRole('button', { name: '高级：分组与采样位置' })); fireEvent.click(await screen.findByRole('button', { name: '管理组与采样位置' }))
  fireEvent.click(screen.getByRole('button', { name: '预览批量新增管理组' }))
  const draft = within(screen.getByRole('dialog', { name: '预览批量新增管理组' }))
  fireEvent.change(draft.getByLabelText('所属基地'), { target: { value: station.station_id } })
  fireEvent.change(draft.getByLabelText('各管理组名称（每行一个）'), { target: { value: group.name } })
  fireEvent.click(draft.getByRole('button', { name: '预览批量新增管理组' }))
  const preview = within(await screen.findByRole('dialog', { name: '结构新增预览' }))
  expect(within(preview.getByRole('table', { name: '新增管理组' })).getByText(group.name, { exact: true })).toBeVisible()
  await waitFor(() => expect(preview.getByRole('button', { name: '应用以上新增结构' })).toBeEnabled())
  fireEvent.click(preview.getByRole('button', { name: '应用以上新增结构' }))
  const apply = within(screen.getByRole('dialog', { name: '应用以上新增结构' }))
  fireEvent.click(apply.getByRole('button', { name: '应用以上新增结构' }))
  await waitFor(() => expect(writes).toHaveLength(2))
  await waitFor(() => expect(screen.queryByRole('dialog', { name: '结构新增预览' })).not.toBeInTheDocument())
  await waitFor(() => expect(releaseBootstrap).toBeTypeOf('function'))
  expect(screen.queryByRole('button', { name: '应用以上新增结构' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '预览批量新增生产单元' })).not.toBeInTheDocument()
  expect(openedCompany()).toBe(company)
  expect(writes[1].body).toMatchObject({ preview_id: 'preview-new', expected_version: 1 })
  await act(async () => releaseBootstrap!())
  fireEvent.click(await screen.findByRole('button', { name: '预览批量新增生产单元' }))
  expect(within(screen.getByRole('dialog', { name: '预览批量新增生产单元' })).getByRole('option', { name: /预览新增甲组/ })).toHaveValue(group.group_id)
  expect(writes).toHaveLength(2)
})
