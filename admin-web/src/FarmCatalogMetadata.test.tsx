import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'

const company = 'catalog-company'
const response = (data: unknown) => new Response(JSON.stringify({ data }), { headers: { 'Content-Type': 'application/json' } })
let grants: string[], warehouse: Record<string, unknown>, writes: Record<string, unknown>[], loseResponse: boolean, malformed: string
let holdNextBootstrap: boolean, releaseBootstrap: (() => void) | undefined
beforeEach(() => {
  sessionStorage.clear()
  grants = ['inventory.read', 'inventory.purchase']; warehouse = { warehouse_id: 'warehouse', organization_id: company, name: '原仓库', warehouse_type: 'COMPANY', status: 'ACTIVE', version: 1 }; writes = []; loseResponse = false; malformed = ''; holdNextBootstrap = false; releaseBootstrap = undefined
  const receipts = new Map<string, Record<string, unknown>>()
  vi.stubGlobal('fetch', vi.fn(async (path: string, init: RequestInit = {}) => {
    if (path.endsWith('/auth/session/bootstrap')) return response({ csrf_token: 'fixture' })
    if (path.split('?')[0].endsWith('/me/companies')) return response({ items: [{ organization_id: company, name: '档案验收公司' }], has_more: false })
    if (path.endsWith('/auth/company-context')) return response({ access_token: 'fixture' })
    if (path.endsWith('/bootstrap')) {
      const snapshot = () => response({ organization: { organization_id: company, name: '档案验收公司' }, member: { user_id: 'owner', permissions: grants }, stations: [], groups: [], units: [], species: [], warehouses: [warehouse], feed_products: [], feed_lots: [], capabilities: {}, business_timezones: {} })
      if (holdNextBootstrap) { holdNextBootstrap = false; return new Promise<Response>(resolve => { releaseBootstrap = () => resolve(snapshot()) }) }
      return snapshot()
    }
    if (path.endsWith('/warehouses/warehouse') && init.method === 'PATCH') {
      const body = JSON.parse(String(init.body)); writes.push(body)
      const previous = receipts.get(body.client_command_id)
      if (previous) return response({ ...previous, replayed: true })
      warehouse = { ...warehouse, ...(body.name ? { name: body.name } : {}), ...(body.status ? { status: body.status } : {}), version: body.expected_version + 1 }
      receipts.set(body.client_command_id, { ...warehouse })
      if (loseResponse) { loseResponse = false; throw new TypeError('server saved, response lost') }
      if (malformed) { const key = malformed; malformed = ''; return response({ ...warehouse, [key]: key === 'version' ? 99 : 'wrong' }) }
      return response(warehouse)
    }
    return response({ items: [], has_more: false })
  }))
})
afterEach(() => vi.unstubAllGlobals())
async function open() {
  render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '档案验收公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '饲料与仓库' }))
  const summary = screen.queryByText('仓库与饲料档案'); if (summary) fireEvent.click(summary)
}
const row = (name: string) => within(screen.getByText(name).closest('.farm-resource-row') as HTMLElement)

it('名称保存丢响应时锁外层并用同命令重试，随后停用恢复均按新版本提交', async () => {
  await open(); fireEvent.click(row('原仓库').getByRole('button', { name: '修改仓库名称' }))
  let form = within(screen.getByRole('dialog', { name: '修改仓库名称' }))
  fireEvent.change(form.getByLabelText('仓库名称'), { target: { value: '新仓库' } }); loseResponse = true
  fireEvent.click(form.getByRole('button', { name: '修改仓库名称' }))
  fireEvent.click(await form.findByRole('button', { name: '用原操作重试' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(writes[0]).toEqual(writes[1]); expect(warehouse.version).toBe(2)
  await screen.findByText('新仓库')
  const stop = row('新仓库').getByRole('button', { name: '停用仓库' })
  await waitFor(() => expect(stop).toBeEnabled())
  fireEvent.click(stop)
  form = within(screen.getByRole('dialog', { name: '停用仓库' })); fireEvent.click(form.getByRole('button', { name: '停用仓库' }))
  const restore = await screen.findByRole('button', { name: '恢复仓库' })
  expect(warehouse.status).toBe('INACTIVE')
  await waitFor(() => expect(restore).toBeEnabled())
  fireEvent.click(restore)
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '恢复仓库' }))
  await screen.findByRole('button', { name: '停用仓库' }); expect(warehouse).toMatchObject({ status: 'ACTIVE', version: 4 })
  expect(writes.slice(2).map(body => body.expected_version)).toEqual([2, 3])
})

it.each(['warehouse_id', 'organization_id', 'version', 'name'])('错误%s回执保留原内容并锁定，原命令正确回执才关闭', async key => {
  await open(); fireEvent.click(row('原仓库').getByRole('button', { name: '修改仓库名称' }))
  const form = within(screen.getByRole('dialog')); fireEvent.change(form.getByLabelText('仓库名称'), { target: { value: '新仓库' } }); malformed = key
  fireEvent.click(form.getByRole('button', { name: '修改仓库名称' })); await form.findByRole('button', { name: '用原操作重试' })
  expect(screen.getByLabelText('当前公司')).toBeDisabled(); expect(form.getByRole('button', { name: '关闭编辑' })).toBeDisabled(); expect(form.getByLabelText('仓库名称')).toHaveValue('新仓库')
  fireEvent.click(form.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  expect(writes[0]).toEqual(writes[1]); expect(warehouse.version).toBe(2)
})

it('只有采购动作不展示库存档案；只有库存查看不展示修改及停用', async () => {
  grants = ['inventory.purchase']; await open(); expect(screen.queryByText('仓库与饲料档案')).not.toBeInTheDocument()
  grants = ['inventory.read']; fireEvent.click(screen.getByRole('button', { name: '刷新工作台' })); fireEvent.click(await screen.findByText('仓库与饲料档案'))
  expect(screen.getByText('原仓库')).toBeVisible(); expect(screen.queryByRole('button', { name: '修改仓库名称' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '停用仓库' })).not.toBeInTheDocument(); expect(writes).toHaveLength(0)
})


it('恢复已确认后即使目录重读尚未完成，下一次修改也用确认的新版本', async () => {
  await open(); fireEvent.click(row('原仓库').getByRole('button', { name: '停用仓库' }))
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '停用仓库' }))
  const restore = await screen.findByRole('button', { name: '恢复仓库' })
  await waitFor(() => expect(restore).toBeEnabled())
  holdNextBootstrap = true
  fireEvent.click(restore)
  fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '恢复仓库' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
  await waitFor(() => expect(releaseBootstrap).toBeTypeOf('function'))
  const rename = row('原仓库').getByRole('button', { name: '修改仓库名称' })
  await waitFor(() => expect(rename).toBeEnabled())
  fireEvent.click(rename)
  const form = within(screen.getByRole('dialog')); fireEvent.change(form.getByLabelText('仓库名称'), { target: { value: '连续修改新名' } })
  fireEvent.click(form.getByRole('button', { name: '修改仓库名称' }))
  releaseBootstrap?.()
  await waitFor(() => expect(writes).toHaveLength(3))
  expect(writes[2].expected_version).toBe(3)
})
