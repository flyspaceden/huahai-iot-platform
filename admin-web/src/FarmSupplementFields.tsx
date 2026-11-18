import { useEffect, useState } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { materialOptions } from './FarmMaterialSource'
import type { FarmPage, FarmResource } from './farmTypes'
import { Button } from './design'

type Row = FarmResource
type Context = { unit: Row; cycles: Row[]; batches: Row[] }
type Props = { client: FarmClient; company: string; allowed: boolean; disabled: boolean; unitId: string; cycleId: string; batchId: string; original?: { unitId: string; cycleId: string; batchId: string }; onSpeciesReady?: (speciesId: string) => void; onReadyChange?: (key: string) => void; onChange: (patch: Record<string, string>) => void }
const text = (value: unknown) => typeof value === 'string' ? value : ''
const batchLabel = (row: Row) => [text(row.species) || '品种未填写', text(row.start_date).slice(0, 10), '批次 ' + (text(row.batch_code).startsWith('FARM-') ? text(row.batch_code).slice(-8) : text(row.batch_code) || text(row.batch_id).slice(-8)), ...(row.status === 'COMPLETED' ? ['已结束'] : [])].filter(Boolean).join(' / ')

async function contextPages(client: FarmClient, company: string, unit: Row, signal: AbortSignal): Promise<Context> {
  const batches: Row[] = [], cursors = new Set<string>(); let cursor = '', cycles: Row[] | null = null
  for (let page = 0; page < 100; page++) {
    const query = new URLSearchParams({ unit_id: text(unit.unit_id), limit: '200' }); if (cursor) query.set('cursor', cursor)
    const result = await client.request<FarmPage<Row> & { unit_id: string; cycles: Row[] }>(client.organizationPath(company, '/production/supplement-options?' + query), 'GET', undefined, signal)
    if (signal.aborted) throw new DOMException('补苗塘口已切换', 'AbortError')
    if (!result || result.unit_id !== unit.unit_id || !Array.isArray(result.items) || !Array.isArray(result.cycles) || typeof result.has_more !== 'boolean' || batches.length + result.items.length > 10_000) throw new Error('补苗资料未完整读取，请重试。')
    if (result.cycles.some(row => !row || !text(row.cycle_id) || row.unit_id !== unit.unit_id || row.station_id !== unit.station_id || !['OPEN', 'CLOSED', 'CONFLICT'].includes(text(row.state)) || !Number.isFinite(Date.parse(text(row.opened_at))) || row.closed_at !== null && !Number.isFinite(Date.parse(text(row.closed_at))))) throw new Error('养殖轮次资料未完整读取，请重试。')
    if (result.items.some(row => !row || !text(row.batch_id) || row.station_id !== unit.station_id || !text(row.species_id) || !text(row.batch_code) || !Number.isFinite(Date.parse(text(row.start_date))) || !['PLANNED', 'ACTIVE', 'COMPLETED'].includes(text(row.status)))) throw new Error('原批次资料未完整读取，请重试。')
    if (cycles && JSON.stringify(cycles) !== JSON.stringify(result.cycles)) throw new Error('养殖轮次刚有更新，请重新读取后核对。')
    cycles = result.cycles; batches.push(...result.items)
    if (!result.has_more) {
      if (new Set(batches.map(row => row.batch_id)).size !== batches.length || new Set(cycles.map(row => row.cycle_id)).size !== cycles.length) throw new Error('补苗资料出现重复，请重新读取。')
      return { unit, batches, cycles }
    }
    if (!result.next_cursor || cursors.has(result.next_cursor)) throw new Error('原批次分页未完成，请重试。')
    cursors.add(result.next_cursor); cursor = result.next_cursor
  }
  throw new Error('原批次过多，未能完整读取，请联系管理员。')
}

export default function FarmSupplementFields({ client, company, allowed, disabled, unitId, cycleId, batchId, original, onSpeciesReady, onReadyChange, onChange }: Props) {
  const [units, setUnits] = useState<Row[] | null>(null), [context, setContext] = useState<Context | null>(null)
  const [unitError, setUnitError] = useState(''), [error, setError] = useState(''), [retry, setRetry] = useState(0), [unitRetry, setUnitRetry] = useState(0), [search, setSearch] = useState('')
  useEffect(() => {
    const controller = new AbortController(); setUnits(null); setUnitError('')
    if (!allowed) return () => controller.abort()
    void materialOptions(client, client.organizationPath(company, '/production/supplement-unit-options'), controller.signal).then(rows => {
      if (controller.signal.aborted) return
      if (rows.some(row => !row || ['unit_id', 'station_id', 'station_name', 'group_id', 'group_name', 'name', 'unit_type', 'status'].some(key => typeof row[key] !== 'string'))) throw new Error('补苗塘口目录未完整读取，请重试。')
      setUnits(rows)
    }).catch(reason => { if (!controller.signal.aborted) setUnitError(farmError(reason)) })
    return () => controller.abort()
  }, [client, company, allowed, unitRetry])
  useEffect(() => {
    const controller = new AbortController(); setContext(null); setError('')
    const unit = units?.find(row => row.unit_id === unitId)
    if (!allowed || !unit) return () => controller.abort()
    void contextPages(client, company, unit, controller.signal).then(result => { if (!controller.signal.aborted) setContext(result) }).catch(reason => { if (!controller.signal.aborted) setError(farmError(reason)) })
    return () => controller.abort()
  }, [client, company, allowed, units, unitId, retry])
  const ready = context?.unit.unit_id === unitId ? context : null, old = original?.unitId === unitId ? original : undefined
  useEffect(() => { onSpeciesReady?.(text(ready?.batches.find(batch => batch.batch_id === batchId)?.species_id)) }, [ready, batchId, onSpeciesReady])
  const selectionReady = Boolean(allowed && units?.some(unit => unit.unit_id === unitId) && ready && (ready.batches.some(batch => batch.batch_id === batchId) || batchId && batchId === old?.batchId) && (!cycleId || ready.cycles.some(cycle => cycle.cycle_id === cycleId) || cycleId === old?.cycleId))
  useEffect(() => { onReadyChange?.(selectionReady ? JSON.stringify([unitId, cycleId, batchId]) : '') }, [selectionReady, unitId, cycleId, batchId, onReadyChange])
  const listedBatches = ready?.batches.filter(batch => batch.batch_id === batchId || !search || batchLabel(batch).includes(search) || text(batch.batch_code).includes(search)) ?? []
  return <div className="farm-supplement-fields">
    <label>补苗塘口<select aria-label="补苗塘口" required disabled={disabled || !units || !allowed} value={unitId} onChange={event => { if (!disabled) { setSearch(''); onChange({ unit_id: event.target.value, cycle_id: '', batch_id: '', species_id: '', alert_standard_id: '' }) } }}><option value="">请选择塘口</option>{units?.map(unit => <option key={text(unit.unit_id)} value={text(unit.unit_id)}>{[text(unit.station_name), text(unit.group_name), text(unit.name)].filter(Boolean).join(' / ')}</option>)}{old && !units?.some(unit => unit.unit_id === old.unitId) && <option value={old.unitId}>原关联塘口（当前目录未列出）</option>}</select></label>
    {unitError && <p role="alert" className="form-error">{unitError}<Button variant="text" size="sm" disabled={disabled} onClick={() => setUnitRetry(value => value + 1)}>重新读取补苗塘口</Button></p>}
    {allowed && !units && !unitError && <p role="status">正在读取补苗塘口…</p>}
    {error && <p role="alert" className="form-error">{error}<Button variant="text" size="sm" disabled={disabled} onClick={() => setRetry(value => value + 1)}>重新读取原批次</Button></p>}
    {allowed && unitId && units && !ready && !error && <p role="status">正在读取轮次与原批次…</p>}
    {!allowed && <p role="status">当前没有补苗操作权限。</p>}
    <label>养殖轮次<select aria-label="补苗养殖轮次" disabled={disabled || !ready || !allowed} value={cycleId} onChange={event => { if (!disabled) onChange({ cycle_id: event.target.value }) }}><option value="">按实际发生时间匹配</option>{ready?.cycles.map(cycle => <option key={text(cycle.cycle_id)} value={text(cycle.cycle_id)}>{text(cycle.opened_at).slice(0, 10)}{cycle.closed_at ? ' 至 ' + text(cycle.closed_at).slice(0, 10) : ''} / {cycle.state === 'OPEN' ? '养殖中' : cycle.state === 'CLOSED' ? '已结束' : '日期待核对'}</option>)}{old?.cycleId && !ready?.cycles.some(cycle => cycle.cycle_id === old.cycleId) && <option value={old.cycleId}>原关联轮次（当前目录未列出）</option>}</select></label>
    <label>查找原批次<input type="search" aria-label="查找原批次" placeholder="鱼种、放养日期或批次号" value={search} disabled={disabled || !ready} onChange={event => setSearch(event.target.value)} /></label><label>对应原批次<select aria-label="对应原批次" required disabled={disabled || !ready || !allowed} value={batchId} onChange={event => { if (!disabled) onChange({ batch_id: event.target.value, alert_standard_id: '', species_id: text(ready?.batches.find(batch => batch.batch_id === event.target.value)?.species_id) }) }}><option value="">请选择原批次</option>{listedBatches.map(batch => <option key={text(batch.batch_id)} value={text(batch.batch_id)}>{batchLabel(batch)}</option>)}{old?.batchId && !ready?.batches.some(batch => batch.batch_id === old.batchId) && <option value={old.batchId}>保留原关联批次（当前目录未列出）</option>}</select></label>
    {ready && !ready.batches.length && <p role="status">同基地授权范围内暂无可选原批次。</p>}
  </div>
}
