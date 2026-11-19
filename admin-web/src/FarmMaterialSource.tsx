import { useEffect, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'
import type { FarmPage, FarmResource } from './farmTypes'
import { inventoryOperationOptions } from './inventoryOperationOptions'
import { Button } from './design'

type Row = FarmResource
export type MaterialMode = 'FEED' | 'RETURN' | 'ALLOCATE'
export const materialReferenceKeys = ['issue_line_id', 'source_binding_revision_id', 'allocation_id', 'allocation_revision_id', 'return_issue_line_id', 'return_issue_revision_id', 'return_allocation_id', 'return_allocation_revision_id']
export const emptyMaterialSource = () => Object.fromEntries([...materialReferenceKeys, 'lot_id', '_material_source', '_source_group', '_source_station'].map(key => [key, '']))
const text = (value: unknown) => typeof value === 'string' ? value : ''
export const materialSelectionKey = (mode: MaterialMode, unit: string, values: Record<string, string>, authority = '') => JSON.stringify([mode, unit, authority, values._material_source, ...materialReferenceKeys.map(key => values[key] ?? ''), values.lot_id, ...(mode === 'ALLOCATE' ? [values._source_station ?? ''] : [])])

export async function materialOptions(client: FarmClient, path: string, signal: AbortSignal, unitId?: string): Promise<Row[]> {
  const rows: Row[] = [], cursors = new Set<string>(); let cursor = ''
  for (let page = 0; page < 100; page++) {
    const result = await client.request<FarmPage<Row> & { unit_id?: string }>(path + (path.includes('?') ? '&' : '?') + 'limit=200' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : ''), 'GET', undefined, signal)
    if (signal.aborted) throw new DOMException('来源已切换', 'AbortError')
    if (!result || typeof result !== 'object') throw new Error('操作目录未完整读取，请重试。')
    if (unitId && result.unit_id !== unitId) throw new Error('来源所属塘口未确认，请重新读取。')
    if (!Array.isArray(result.items) || typeof result.has_more !== 'boolean' || rows.length + result.items.length > 10_000) throw new Error('领料来源未完整读取，请重试。')
    rows.push(...result.items)
    if (!result.has_more) return rows
    if (!result.next_cursor || cursors.has(result.next_cursor)) throw new Error('领料来源分页未完成，请重试。')
    cursors.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new Error('领料来源过多，请联系管理员。')
}

export default function FarmMaterialSource({ client, company, mode, unitId, names, values, allowed, disabled, original, timeZone, onChange, fullReadAllowed = true, authorityKey = '', onReadyChange }: { client: FarmClient; company: string; mode: MaterialMode; unitId: string; names: Map<string, string>; values: Record<string, string>; allowed: boolean; disabled: boolean; original?: Record<string, string>; timeZone?: string; onChange: (patch: Record<string, string>) => void; fullReadAllowed?: boolean; authorityKey?: string; onReadyChange?: (key: string) => void }) {
  const feedUnit = mode === 'FEED' ? unitId : ''
  const context = JSON.stringify([company, mode, feedUnit, allowed, fullReadAllowed, authorityKey])
  const [catalog, setCatalog] = useState<{ context: string; issues: Row[]; allocations: Row[] } | null>(null), [error, setError] = useState(''), [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController(); setCatalog(null); setError('')
    if (!allowed) return () => controller.abort()
    const path = (suffix: string) => client.organizationPath(company, suffix)
    if (mode === 'FEED' && !feedUnit) { setCatalog({ context, issues: [], allocations: [] }); return () => controller.abort() }
    const read = mode === 'FEED' ? materialOptions(client, path('/production/feed-sources?unit_id=' + encodeURIComponent(feedUnit)), controller.signal, feedUnit).then(items => {
      if (items.some(row => !text(row.issue_line_id) || !text(row.source_binding_revision_id) || !text(row.lot_id) || typeof row.feed_name !== 'string' || typeof row.brand !== 'string' || typeof row.lot_number !== 'string' || typeof row.source_quantity_kg !== 'string' || !Number.isFinite(Date.parse(text(row.occurred_at))) || Boolean(row.allocation_id) !== Boolean(row.allocation_revision_id))) throw new Error('投喂来源资料未完整读取，请重试。')
      return [items.filter(row => !row.allocation_id).map(row => ({ ...row, line_id: row.issue_line_id, revision_id: row.source_binding_revision_id, recipient_unit_id: feedUnit, quantity_kg: row.source_quantity_kg })), items.filter(row => row.allocation_id).map(row => ({ ...row, revision_id: row.allocation_revision_id, source_issue_line_id: row.issue_line_id, to_unit_id: feedUnit, quantity_kg: row.source_quantity_kg }))]
    }) : (mode === 'ALLOCATE' || !fullReadAllowed) ? inventoryOperationOptions(client, company, mode, 'sources', controller.signal).then(rows => [rows.filter(row => row.source_kind === 'ISSUE').map(row => ({ ...row, line_id: row.issue_line_id, revision_id: row.source_binding_revision_id, quantity_kg: row.source_quantity_kg })), rows.filter(row => row.source_kind === 'ALLOCATION').map(row => ({ ...row, revision_id: row.allocation_revision_id, source_issue_line_id: row.issue_line_id, to_unit_id: row.recipient_unit_id, quantity_kg: row.source_quantity_kg }))]) : Promise.all([materialOptions(client, path('/material-issues'), controller.signal), materialOptions(client, path('/material-allocations'), controller.signal)])
    void read.then(([issues, allocations]) => {
      if (controller.signal.aborted) return
      if (issues.some(row => !text(row.line_id) || !text(row.revision_id) || !text(row.lot_id)) || allocations.some(row => !text(row.allocation_id) || !text(row.revision_id) || !text(row.source_issue_line_id) || !text(row.source_binding_revision_id) || !text(row.to_unit_id) || !text(row.lot_id))) throw new Error('来源绑定资料不完整，请重新读取。')
      setCatalog({ context, issues, allocations })
    }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) })
    return () => controller.abort()
  }, [client, context, retry])
  const readyCatalog = catalog?.context === context ? catalog : null
  const issues = (readyCatalog?.issues ?? []).filter(row => mode === 'ALLOCATE' ? Boolean(row.recipient_group_id) : mode === 'FEED' ? row.recipient_unit_id === unitId : true)
  const allocations = (readyCatalog?.allocations ?? []).filter(row => mode !== 'FEED' || row.to_unit_id === unitId)
  const choices = [...issues.map(row => ({ key: 'issue:' + row.line_id, row, allocated: false })), ...(mode === 'ALLOCATE' ? [] : allocations.map(row => ({ key: 'allocation:' + row.allocation_id, row, allocated: true })))]
  const name = (id: unknown, fallback: string) => names.get(text(id)) || [...(readyCatalog?.issues ?? []), ...(readyCatalog?.allocations ?? [])].flatMap(row => [[row.lot_id, row.lot_number], [row.recipient_unit_id, row.recipient_unit_name], [row.recipient_group_id, row.recipient_group_name], [row.from_warehouse_id, row.from_warehouse_name]]).find(([key, label]) => key === id && label)?.[1] as string || fallback
  function select(key: string) {
    if (disabled) return
    if (key === 'original' && original) { onChange({ ...emptyMaterialSource(), ...Object.fromEntries([...materialReferenceKeys, 'lot_id', ...(mode === 'RETURN' ? ['to_warehouse_id'] : mode === 'ALLOCATE' ? ['_source_station', '_source_group'] : [])].map(field => [field, original[field] ?? ''])), _material_source: 'original' }); return }
    if (!readyCatalog) return
    const option = choices.find(item => item.key === key), patch = emptyMaterialSource()
    if (option) {
      const { row, allocated } = option
      const issue = allocated ? readyCatalog.issues.find(item => item.line_id === row.source_issue_line_id && item.revision_id === row.source_binding_revision_id) : row
      const prefix = mode === 'RETURN' ? 'return_' : ''
      patch[prefix + 'issue_line_id'] = text(allocated ? row.source_issue_line_id : row.line_id)
      patch[mode === 'RETURN' ? 'return_issue_revision_id' : 'source_binding_revision_id'] = text(allocated ? row.source_binding_revision_id : row.revision_id)
      if (allocated) { patch[prefix + 'allocation_id'] = text(row.allocation_id); patch[prefix + 'allocation_revision_id'] = text(row.revision_id) }
      patch.lot_id = text(row.lot_id); patch._material_source = key; patch._source_group = text(row.recipient_group_id); patch._source_station = text(row.station_id)
      if (mode === 'RETURN') patch.to_warehouse_id = text(row.from_warehouse_id ?? issue?.from_warehouse_id)
    }
    onChange(patch)
  }
  const selected = choices.find(item => item.key === values._material_source), prefix = mode === 'RETURN' ? 'return_' : ''
  const bindingMatches = selected && values.lot_id === selected.row.lot_id && values[prefix + 'issue_line_id'] === (selected.allocated ? selected.row.source_issue_line_id : selected.row.line_id) && values[mode === 'RETURN' ? 'return_issue_revision_id' : 'source_binding_revision_id'] === (selected.allocated ? selected.row.source_binding_revision_id : selected.row.revision_id) && (values[prefix + 'allocation_id'] || '') === (selected.allocated ? selected.row.allocation_id : '') && (values[prefix + 'allocation_revision_id'] || '') === (selected.allocated ? selected.row.revision_id : '') && (mode !== 'ALLOCATE' || values._source_station === selected.row.station_id)
  const ready = Boolean(original && values._material_source === 'original' || allowed && readyCatalog && bindingMatches)
  const selectionKey = ready ? materialSelectionKey(mode, unitId, values, authorityKey) : ''
  useEffect(() => { onReadyChange?.(selectionKey) }, [selectionKey, onReadyChange])
  const blocked = disabled || !readyCatalog && !original || mode === 'FEED' && !unitId && !original
  return <div className="farm-material-source">
    <label>领料来源<select aria-label="领料来源" required disabled={blocked} value={original && values._material_source === 'original' ? 'original' : choices.some(item => item.key === values._material_source) ? values._material_source : ''} onChange={event => select(event.target.value)}><option value="">{mode === 'FEED' && !unitId ? '请先选择塘口' : '请选择领料或分料记录'}</option>{original && <option value="original">保留原来源 / {mode === 'ALLOCATE' ? original._source_label || '原饲料批号（历史名称待核对）' : name(original.lot_id, '原饲料批号')}</option>}{choices.map(({ key, row, allocated }) => <option value={key} key={key}>{name(allocated ? row.to_unit_id : row.recipient_unit_id ?? row.recipient_group_id, allocated ? '分料到塘' : '领料去向')} / {[text(row.brand), text(row.feed_name), text(row.lot_number)].filter(Boolean).join(' / ') || name(row.lot_id, '饲料批号未命名')} / {allocated ? '分料' : '领料'} {String(row.quantity_kg)} 公斤{row.occurred_at ? ' / ' + new Date(text(row.occurred_at)).toLocaleString('zh-CN', { hour12: false, ...(text(row.business_timezone) || timeZone ? { timeZone: text(row.business_timezone) || timeZone } : {}) }) + (text(row.business_timezone) || timeZone ? '（基地时间）' : '（电脑时间）') : ''}</option>)}</select></label>
    {!allowed ? <p role="status">{original ? '保留原来源；当前无权选择其他领料记录。' : '当前没有查看领料来源的权限。'}</p> : error ? <p role="alert" className="form-error">{error}<Button variant="text" size="sm" disabled={disabled} onClick={() => { if (!original) onChange(emptyMaterialSource()); setRetry(value => value + 1) }}>重新读取来源</Button></p> : !readyCatalog ? <p role="status">正在读取领料来源…</p> : !choices.length && !original && (mode !== 'FEED' || unitId) ? <p role="status">暂无可选来源，请先记录{mode === 'ALLOCATE' ? '管理组领料' : '领料或分料'}。</p> : null}
    {mode === 'RETURN' && values._material_source && !values.to_warehouse_id && <p role="status">请核对原领料仓库后，选择退回仓库。</p>}
    {values._material_source && <div className="farm-source-summary"><span>饲料批号</span><strong>{mode === 'ALLOCATE' && values._material_source === 'original' ? original?._source_label || '原饲料批号（历史名称待核对）' : name(values.lot_id, '批号未命名')}</strong>{mode === 'RETURN' && values.to_warehouse_id && <><span>退回仓库</span><strong>{name(values.to_warehouse_id, '原领料仓库')}</strong></>}</div>}
  </div>
}
