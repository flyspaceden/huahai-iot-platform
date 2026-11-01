import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { inventoryOperationOptions } from './inventoryOperationOptions'
import FarmMaterialSource, { materialSelectionKey } from './FarmMaterialSource'
import { FarmRequestError, type FarmClient } from './api/farm'
const source = { source_kind: 'ISSUE', source_id: 'issue', issue_line_id: 'issue', source_binding_revision_id: 'revision', allocation_id: null, allocation_revision_id: null, lot_id: 'lot', feed_name: '配合饲料', brand: '品牌甲', lot_number: '批次甲', source_quantity_kg: '20.125', occurred_at: '2026-10-25T02:00:00Z', recipient_unit_id: 'pond', recipient_unit_name: '塘A', recipient_group_id: null, recipient_group_name: null, station_id: 'base', station_name: '海湾基地', business_timezone: 'Asia/Shanghai', from_warehouse_id: 'warehouse', from_warehouse_name: '基地仓' }
const envelope = (items: unknown[], extra = {}) => ({ operation: 'RETURN', kind: 'sources', items, has_more: false, next_cursor: null, ...extra })
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const values = { _material_source: 'issue:issue', issue_line_id: '', source_binding_revision_id: '', allocation_id: '', allocation_revision_id: '', return_issue_line_id: 'issue', return_issue_revision_id: 'revision', return_allocation_id: '', return_allocation_revision_id: '', lot_id: 'lot', to_warehouse_id: 'warehouse' }
it('完整分页返回原十进制必要字段，剔除额外余额资料，未到末页不返回部分候选', async () => {
  let second!: (value: unknown) => void
  const request = vi.fn().mockImplementation(async (path: string) => path.includes('cursor=next') ? new Promise(resolve => { second = resolve }) : envelope([{ ...source, warehouse_balance: 'secret-balance' }], { has_more: true, next_cursor: 'next' })), result = vi.fn()
  const pending = inventoryOperationOptions(clientFor(request), 'A', 'RETURN', 'sources', new AbortController().signal).then(result)
  await waitFor(() => expect(second).toBeTypeOf('function')); expect(result).not.toHaveBeenCalled(); second(envelope([{ ...source, source_id: 'issue2', issue_line_id: 'issue2' }])); await pending
  expect(result.mock.calls[0][0]).toHaveLength(2); expect(result.mock.calls[0][0][0].source_quantity_kg).toBe('20.125'); expect(result.mock.calls[0][0][0]).not.toHaveProperty('warehouse_balance')
})
it.each([
  { items: [{ ...source, source_id: 'wrong-source' }] },
  { items: [{ ...source, occurred_at: '2026-10-25T02:00:00' }] },
  { items: [{ ...source, occurred_at: '2026-13-25T02:00:00Z' }] },
  { items: [{ ...source, issue_line_id: '' }] },
  { items: [{ ...source, source_binding_revision_id: ' ' }] },
  { items: [{ ...source, allocation_id: '', allocation_revision_id: '' }] },
  { items: [{ ...source, source_kind: 'ALLOCATION', allocation_id: 'allocation', allocation_revision_id: 'allocation-revision' }] },
  { items: [{ ...source, source_kind: 'ALLOCATION', source_id: 'allocation', allocation_id: 'allocation', allocation_revision_id: '' }] },
  { operation: 'ISSUE' }, { kind: 'warehouses' }, { has_more: true, next_cursor: null }, { items: [source, source] }, { items: [{ ...source, source_binding_revision_id: null }] }, { items: [{ ...source, source_quantity_kg: 'bad' }] }, { items: [{ ...source, station_id: null }] }, { items: [{ ...source, business_timezone: 'invalid-timezone' }] },
])('错误上下文、不完整分页或绑定均失败，不展示可提交资料%j', async patch => {
  const request = vi.fn().mockResolvedValue(envelope([source], patch))
  await expect(inventoryOperationOptions(clientFor(request), 'A', 'RETURN', 'sources', new AbortController().signal)).rejects.toThrow()
})
it('已展示来源后权限代次更新并403，不复活旧目录或开放保存准备态', async () => {
  const ready = vi.fn(), request = vi.fn().mockResolvedValueOnce(envelope([source])).mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '目录已撤权', 403)), client = clientFor(request), props = { client, company: 'A', mode: 'RETURN' as const, unitId: '', names: new Map<string, string>(), values, allowed: true, disabled: false, fullReadAllowed: false, onChange: vi.fn(), onReadyChange: ready }
  const view = render(<FarmMaterialSource {...props} authorityKey="grant-1" />); await waitFor(() => expect(screen.getByRole('combobox', { name: '领料来源' })).toBeEnabled()); await waitFor(() => expect(ready.mock.calls.at(-1)?.[0]).not.toBe(''))
  view.rerender(<FarmMaterialSource {...props} authorityKey="grant-2" />); await screen.findByRole('alert'); expect(screen.getByRole('combobox', { name: '领料来源' })).toBeDisabled(); expect(screen.queryByRole('option', { name: /批次甲/ })).not.toBeInTheDocument(); expect(ready).toHaveBeenLastCalledWith('')
})
it('换公司或权限后的迟到成功不能覆盖新来源，撤权不使用旧候选', async () => {
  let finish!: (value: unknown) => void
  const request = vi.fn().mockImplementation(async (path: string) => path.includes('/A/') ? new Promise(resolve => { finish = resolve }) : envelope([{ ...source, source_id: 'new', issue_line_id: 'new', lot_number: '公司B批号' }])), client = clientFor(request), props = { client, mode: 'RETURN' as const, unitId: '', names: new Map<string, string>(), values, allowed: true, disabled: false, fullReadAllowed: false, onChange: vi.fn() }
  const view = render(<FarmMaterialSource {...props} company="A" />); await waitFor(() => expect(finish).toBeTypeOf('function')); view.rerender(<FarmMaterialSource {...props} company="B" />); await screen.findByRole('option', { name: /公司B批号/ }); await act(async () => finish(envelope([source]))); expect(screen.queryByRole('option', { name: /批次甲/ })).not.toBeInTheDocument(); view.rerender(<FarmMaterialSource {...props} company="B" allowed={false} />); expect(screen.getByRole('combobox', { name: '领料来源' })).toBeDisabled(); expect(screen.queryByRole('option', { name: /公司B批号/ })).not.toBeInTheDocument()
})
it('第二页CURSOR_INVALID使整次来源读取失败，不退回第一页', async () => {
  const request = vi.fn().mockResolvedValueOnce(envelope([source], { has_more: true, next_cursor: 'next' })).mockRejectedValueOnce(new FarmRequestError('CURSOR_INVALID', '范围已变', 409))
  await expect(inventoryOperationOptions(clientFor(request), 'A', 'RETURN', 'sources', new AbortController().signal)).rejects.toMatchObject({ reasonCode: 'CURSOR_INVALID' })
})

it('合法分料来源ID与版本及显式偏移日期可用，原精度和时区保持不变', async () => {
  const row = { ...source, source_kind: 'ALLOCATION', source_id: 'allocation', allocation_id: 'allocation', allocation_revision_id: 'allocation-revision', occurred_at: '2026-10-25T10:00:00.123456+08:00' }, request = vi.fn().mockResolvedValue(envelope([row]))
  const result = await inventoryOperationOptions(clientFor(request), 'A', 'RETURN', 'sources', new AbortController().signal)
  expect(result[0]).toMatchObject({ source_id: 'allocation', issue_line_id: 'issue', source_binding_revision_id: 'revision', allocation_id: 'allocation', allocation_revision_id: 'allocation-revision', occurred_at: row.occurred_at, source_quantity_kg: '20.125' })
})


it('完整库存权限分料仍走必要来源，保旧领料版本与基地供历史换组目标选择', async () => {
  const groupSource = { ...source, recipient_group_id: 'old-group', recipient_group_name: '旧组', recipient_unit_id: null, recipient_unit_name: null }, request = vi.fn().mockResolvedValue({ ...envelope([groupSource]), operation: 'ALLOCATE' }), change = vi.fn()
  render(<FarmMaterialSource client={clientFor(request)} company="A" mode="ALLOCATE" unitId="" names={new Map()} values={{}} allowed disabled={false} fullReadAllowed onChange={change} />)
  await screen.findByRole('option', { name: /批次甲/ })
  fireEvent.change(screen.getByRole('combobox', { name: '领料来源' }), { target: { value: 'issue:issue' } })
  expect(request.mock.calls.every(([path]) => String(path).includes('/inventory/operation-options?'))).toBe(true)
  expect(change).toHaveBeenLastCalledWith(expect.objectContaining({ issue_line_id: 'issue', source_binding_revision_id: 'revision', _source_group: 'old-group', _source_station: source.station_id }))
})


it('分料内部基地缺失或与所选源不一致时不开放提交准备态', async () => {
  const groupSource = { ...source, recipient_group_id: 'old-group', recipient_group_name: '旧组', recipient_unit_id: null, recipient_unit_name: null }, request = vi.fn().mockResolvedValue({ ...envelope([groupSource]), operation: 'ALLOCATE' }), ready = vi.fn()
  const selected = { ...values, issue_line_id: 'issue', source_binding_revision_id: 'revision', _source_station: 'base' }, props = { client: clientFor(request), company: 'A', mode: 'ALLOCATE' as const, unitId: '', names: new Map<string, string>(), allowed: true, disabled: false, fullReadAllowed: true, onChange: vi.fn(), onReadyChange: ready }
  const view = render(<FarmMaterialSource {...props} values={selected} />)
  await waitFor(() => expect(ready.mock.calls.at(-1)?.[0]).toBe(materialSelectionKey('ALLOCATE', '', selected)))
  view.rerender(<FarmMaterialSource {...props} values={{ ...selected, _source_station: 'other' }} />); await waitFor(() => expect(ready).toHaveBeenLastCalledWith(''))
  expect(materialSelectionKey('ALLOCATE', '', selected)).not.toBe(materialSelectionKey('ALLOCATE', '', { ...selected, _source_station: '' }))
})
