import type { FarmClient } from './api/farm'
import type { FarmResource } from './farmTypes'

export type InventoryOperation = 'PURCHASE' | 'TRANSFER' | 'ISSUE' | 'RETURN' | 'ALLOCATE'
export type InventoryOptionKind = 'warehouses' | 'lots' | 'groups' | 'units' | 'sources' | 'products' | 'stations'
const fields: Record<InventoryOptionKind, string[]> = {
  warehouses: ['warehouse_id', 'name', 'warehouse_type', 'station_id', 'station_name', 'business_timezone'],
  lots: ['lot_id', 'lot_number', 'product_id', 'feed_name', 'brand'], products: ['product_id', 'name', 'brand'],
  groups: ['group_id', 'name', 'station_id', 'station_name', 'business_timezone'],
  units: ['unit_id', 'name', 'unit_type', 'group_id', 'group_name', 'station_id', 'station_name', 'business_timezone'],
  stations: ['station_id', 'name', 'business_timezone'],
  sources: ['source_kind', 'source_id', 'issue_line_id', 'source_binding_revision_id', 'allocation_id', 'allocation_revision_id', 'lot_id', 'feed_name', 'brand', 'lot_number', 'source_quantity_kg', 'occurred_at', 'recipient_unit_id', 'recipient_unit_name', 'recipient_group_id', 'recipient_group_name', 'station_id', 'station_name', 'business_timezone', 'from_warehouse_id', 'from_warehouse_name'],
}
const nullable = new Set(['business_timezone', 'station_id', 'station_name', 'allocation_id', 'allocation_revision_id', 'recipient_unit_id', 'recipient_unit_name', 'recipient_group_id', 'recipient_group_name', 'from_warehouse_id', 'from_warehouse_name'])
const ids: Record<InventoryOptionKind, string> = { warehouses: 'warehouse_id', lots: 'lot_id', products: 'product_id', groups: 'group_id', units: 'unit_id', stations: 'station_id', sources: 'source_id' }
export async function inventoryOperationOptions(client: FarmClient, company: string, operation: InventoryOperation, kind: InventoryOptionKind, signal: AbortSignal): Promise<FarmResource[]> {
  const rows: FarmResource[] = [], cursors = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page++) {
    const query = new URLSearchParams({ operation, kind, limit: '200' }); if (cursor) query.set('cursor', cursor)
    const value = await client.request<{ operation: string; kind: string; items: FarmResource[]; has_more: boolean; next_cursor: string | null }>(client.organizationPath(company, '/inventory/operation-options?' + query), 'GET', undefined, signal)
    if (signal.aborted) throw new DOMException('库存操作已切换', 'AbortError')
    if (!value || value.operation !== operation || value.kind !== kind || !Array.isArray(value.items) || typeof value.has_more !== 'boolean' || value.next_cursor !== null && typeof value.next_cursor !== 'string' || rows.length + value.items.length > 10000) throw new Error('本次库存操作选项未完整读取，请重试。')
    for (const row of value.items) {
      if (!row || fields[kind].some(key => typeof row[key] !== 'string' && !(nullable.has(key) && (key === 'business_timezone' || kind === 'warehouses' || kind === 'sources' && !['station_id', 'station_name'].includes(key)) && row[key] === null)) || typeof row[ids[kind]] !== 'string' || !row[ids[kind]]) throw new Error('本次库存操作选项不完整，请重试。')
      if (fields[kind].includes('business_timezone') && row.business_timezone !== null) { try { new Intl.DateTimeFormat('zh-CN', { timeZone: String(row.business_timezone) }) } catch { throw new Error('基地时区选项不完整，请重新读取。') } }
      if (kind === 'sources') {
        const nonempty = (key: string) => typeof row[key] === 'string' && Boolean(row[key].trim())
        const dated = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})$/.test(String(row.occurred_at)) && Number.isFinite(Date.parse(String(row.occurred_at)))
        const binding = row.source_kind === 'ISSUE' ? row.source_id === row.issue_line_id && row.allocation_id === null && row.allocation_revision_id === null : row.source_kind === 'ALLOCATION' && nonempty('allocation_id') && nonempty('allocation_revision_id') && row.source_id === row.allocation_id
        if (!nonempty('issue_line_id') || !nonempty('source_binding_revision_id') || !/^\d+(?:\.\d+)?$/.test(String(row.source_quantity_kg)) || !dated || !binding) throw new Error('领料来源绑定不完整，请重新读取。')
      }
      rows.push(Object.fromEntries(fields[kind].map(key => [key, row[key]])))
    }
    if (!value.has_more) {
      if (value.next_cursor !== null || new Set(rows.map(row => kind === 'sources' ? row.source_kind + ':' + row.source_id : row[ids[kind]])).size !== rows.length) throw new Error('本次库存操作选项分页有误，请重试。')
      return rows
    }
    if (!value.next_cursor || cursors.has(value.next_cursor)) throw new Error('本次库存操作选项分页未完成，请重试。')
    cursors.add(value.next_cursor); cursor = value.next_cursor
  }
  throw new Error('本次库存操作选项过多，请联系管理员。')
}
