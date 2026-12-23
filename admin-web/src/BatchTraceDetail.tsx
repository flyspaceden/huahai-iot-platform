import Identifier from './Identifier'
import type { ReactNode } from 'react'
import { collectionTime } from './collectionTime'
import { ListFrame, useListView } from './design'
import './batch-trace-detail.css'

type Row = Record<string, unknown>
const row = (value: unknown): Row => value && typeof value === 'object' && !Array.isArray(value) ? value as Row : {}
const rows = (value: unknown): Row[] => Array.isArray(value) ? value.map(row) : []
const text = (value: unknown) => value === null || value === undefined ? '' : String(value)
const present = (value: unknown) => value !== null && value !== undefined && value !== ''
const cycleStates: Record<string, string> = { OPEN: '养殖中', CLOSED: '已结束', CONFLICT: '结束依据冲突', VOIDED: '已作废' }
const batchStates: Record<string, string> = { PLANNED: '待开始', ACTIVE: '养殖中', COMPLETED: '已结束', CANCELLED: '已取消' }
const terms: Record<string, string> = {
  NONE: '无结束依据冲突', DIRECT: '直接放养', TRANSFER_CONTEXT: '转塘带入', HISTORICAL_UNRESOLVED: '历史来源待核对',
  UNIT_CYCLE_ONLY: '数量仅按塘和轮次统计', STOCK: '首次放养', SUPPLEMENT: '补苗',
  AUTO_COMPLETE: '全部去向结束', AUTO_REOPEN: '恢复养殖', AUTO_CANCEL: '批次取消', CLOSURE_CONFLICT: '结束依据冲突',
  ALL_DESTINATIONS_CLOSED: '各去向结束状态重新核对', LATE_NEW_DESTINATION: '新增或更正养殖去向',
  CLOSE_BASIS_REVOKED_NEW_CYCLE: '结束依据撤销后出现其他轮次', INITIAL_STOCK_VOIDED_NO_DOWNSTREAM: '首放已撤销，且无后续去向',
  INITIAL_STOCK_SOURCE_REMOVED: '首放已更正到其他塘，原轮作废', INITIAL_STOCK_SOURCE_RESTORED: '首放已更正回原塘，原轮恢复',
  INITIAL_STOCK_RESTORE_NEW_CYCLE_CONFLICT: '原轮恢复时已有其他轮次，请核对', INITIAL_STOCK_SOURCE_REMOVED_WITH_FACTS: '首放已移出，原轮仍有后续作业需核对',
  EVENT_BEFORE_CYCLE_START: '开始前仍有作业', EVENT_AFTER_CYCLE_END: '结束后仍有作业', CYCLE_START_AFTER_END: '开始晚于结束', CYCLE_DATE_OVERLAP: '养殖轮次重叠',
  REPORTED: '报数', ESTIMATED: '估数', MEASURED: '实测', VOID: '已撤销', CREATE: '首次登记', CORRECT: '已更正',
}
const labels: Record<string, string> = {
  batch: '批次档案', cycles: '各塘轮次', edges: '转塘记录', intakes: '放养来源', lifecycle_events: '结束与恢复历史', source_contexts: '来源关联历史', source_precision: '数量口径',
  batch_id: '批次编号', batch_code: '批次号', species: '鱼种', species_id: '鱼种', status: '批次状态', start_date: '开始日期', end_date: '结束日期',
  organization_id: '公司', station_id: '基地', unit_id: '塘', template_id: '模板编号', template_version: '模板版本', created_from_record_id: '建批记录编号',
  lineage_version: '来源版本', lifecycle_issue_state: '结束依据状态', last_lifecycle_event_id: '最近状态变更编号', version: '资料版本',
  cycle_id: '轮次', opened_at: '开始时间', closed_at: '结束时间', state: '轮次状态', open_record_id: '开始记录编号', close_record_id: '结束记录编号', void_record_id: '作废记录编号',
  date_issue_codes: '日期核对事项', date_issue_revision_id: '日期核对依据版本编号', intake_id: '来源编号', source_line_id: '来源明细编号', intake_kind: '放养方式',
  supplier_name: '供应商', source_reference: '来源凭据', arrival_at: '进场时间', record_id: '作业记录编号', edge_id: '转塘关系编号', revision_id: '作业版本编号',
  from_cycle_id: '来源轮次', to_cycle_id: '接收轮次', target_line_id: '接收明细编号', occurred_at: '发生时间', lifecycle_event_id: '状态变更编号', action: '状态变化',
  reason_code: '变化原因', trigger_revision_id: '触发作业版本编号', trigger_record_id: '触发作业编号', relevant_cycles: '所依据的轮次', basis_hash: '依据校验值', computed_at: '核对时间',
  basis: '来源关系', interpretation_version: '解释版本', valid_from: '解释版本开始', valid_until: '解释版本结束', created_at: '登记时间', updated_at: '更新时间',
  count: '记录数量', count_value: '记录数量', weight_kg: '记录重量（公斤）', quantity_unit: '数量单位', measurement_basis: '数量依据', operation: '记录操作', note: '备注',
}
const enumKeys = new Set(['lifecycle_issue_state', 'basis', 'source_precision', 'intake_kind', 'action', 'reason_code', 'date_issue_codes', 'measurement_basis', 'operation'])
const term = (value: unknown, fallback = '资料待核对') => Object.hasOwn(terms, text(value)) ? terms[text(value)] : fallback
const state = (value: unknown, mapping: Record<string, string>) => Object.hasOwn(mapping, text(value)) ? mapping[text(value)] : '状态待核对'

function Facts({ entries }: { entries: Array<[string, ReactNode]> }) {
  return <dl className="batch-trace-facts">{entries.map(([label, value], index) => <div key={index}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

/** 批次养得久了，来源、轮次、转塘都会很长：一页 10 条，少的时候和原来一样直接摆着。 */
function Paged({ id, scope, label, items, children }: { id: string; scope: string; label: string; items: unknown[]; children: (item: unknown, index: number) => ReactNode }) {
  const list = useListView(items.map((item, index) => ({ item, index })), { id: 'farm.batch.' + id, scope, size: 10 })
  return <ListFrame list={list} label={label}><ul className="batch-trace-list">{list.rows.map(({ item, index }) => <li key={index}>{children(item, index)}</li>)}</ul></ListFrame>
}

export default function BatchTraceDetail({ value, names, timezones = {} }: { value: unknown; names: Map<string, string>; timezones?: Record<string, string> }) {
  const detail = row(value), batch = row(detail.batch), cycles = rows(detail.cycles), intakes = rows(detail.intakes), edges = rows(detail.edges), events = rows(detail.lifecycle_events), contexts = rows(detail.source_contexts)
  const name = (id: unknown) => names.get(text(id)) !== text(id) ? names.get(text(id)) : undefined
  const species = name(batch.species_id) || text(batch.species) || '鱼种未提供'
  const batchCode = text(batch.batch_code), scope = text(batch.batch_id)
  const title = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i.test(batchCode) ? `${species}批次` : batchCode || '批次名称未提供'
  const time = (value: unknown, station = batch.station_id) => {
    if (!present(value)) return '未提供'
    const raw = text(value)
    if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw
    const zone = timezones[text(station)], formatted = collectionTime(raw, zone)
    return zone === 'Asia/Shanghai' && formatted !== '时间待核对' ? new Intl.DateTimeFormat('sv-SE', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).format(new Date(raw)) : formatted
  }
  const pond = (cycle: Row) => name(cycle.unit_id) || '塘名称未取得'
  const cycleName = (id: unknown) => {
    const cycle = cycles.find(item => item.cycle_id === id)
    return cycle ? `${pond(cycle)} · ${time(cycle.opened_at, cycle.station_id)}开始` : '轮次资料未取得'
  }
  const latest = events.find(event => event.lifecycle_event_id === batch.last_lifecycle_event_id)
  const invalidCollections = ['cycles', 'intakes', 'edges', 'lifecycle_events', 'source_contexts'].some(key => !Array.isArray(detail[key]) || (detail[key] as unknown[]).some(item => !item || typeof item !== 'object' || Array.isArray(item)))
  const warningCount = cycles.filter(cycle => ['CONFLICT', 'VOIDED'].includes(text(cycle.state)) || !Object.hasOwn(cycleStates, text(cycle.state)) || (Array.isArray(cycle.date_issue_codes) && cycle.date_issue_codes.length > 0)).length
  const unresolved = contexts.some(context => context.basis === 'HISTORICAL_UNRESOLVED')
  function archiveValue(value: unknown, key: string): ReactNode {
    if (!present(value)) return '未提供'
    if (Array.isArray(value)) return value.length ? <ul>{value.map((item, index) => <li key={index}>{archiveValue(item, key)}</li>)}</ul> : '无记录'
    if (typeof value === 'object') return <Facts entries={Object.entries(row(value)).map(([field, entry]) => [Object.hasOwn(labels, field) ? labels[field] : '其他资料（见原始资料）', archiveValue(entry, field)])} />
    if (key === 'state') return state(value, cycleStates)
    if (key === 'status') return state(value, batchStates)
    if (enumKeys.has(key)) return term(value)
    if (/_at$/.test(key) || ['valid_from', 'valid_until'].includes(key)) return time(value)
    if (/(?:_id|_hash)$/.test(key)) return <>{names.get(text(value)) || (key.includes('cycle') ? cycleName(value) : null)}<span className="batch-trace-id"><Identifier value={text(value)} label={labels[key] ?? '编号'}/></span></>
    return typeof value === 'boolean' ? value ? '是' : '否' : text(value)
  }
  return <div className="batch-trace">
    <section aria-label="批次概况" className="batch-trace-overview">
      <header><h3>{title}</h3><span className="batch-trace-status">{state(batch.status, batchStates)}</span></header>
      <Facts entries={[
        ['鱼种', species],
        ['开始日期', time(batch.start_date)], ['结束日期', present(batch.end_date) ? time(batch.end_date) : batch.status === 'ACTIVE' ? '尚未结束' : '未提供'],
      ]} />
      {present(batch.lifecycle_issue_state) && batch.lifecycle_issue_state !== 'NONE' && <p className="batch-trace-warning" role="status">{term(batch.lifecycle_issue_state, '结束依据状态待核对')}</p>}
      {warningCount > 0 && <p className="batch-trace-warning" role="status">有 {warningCount} 个轮次存在冲突、作废或待核对事项，详见各塘轮次。</p>}
      {unresolved && <p className="batch-trace-warning" role="status">存在待核对的历史来源，详见来源关联历史。</p>}
      {(invalidCollections || !present(batch.batch_id)) && <p className="batch-trace-warning" role="status">批次资料未完整读取，请关闭后重新打开。</p>}
      <p className="batch-trace-note">{detail.source_precision === 'UNIT_CYCLE_ONLY' ? '数量按塘和轮次统计；混养后的存量、死亡与捕捞未分摊到各来源。' : '来源数量口径待核对。'}</p>
    </section>

    <section aria-label="放养来源与供应商"><h3>放养来源与供应商</h3>
      {intakes.length ? <><p className="batch-trace-note">含历次登记与更正前资料，有效性以对应作业记录为准。</p><Paged id="intakes" scope={scope} label="放养来源" items={intakes}>{item => { const intake = item as Row; return <>
        <header><strong>{term(intake.intake_kind, '放养方式待核对')}</strong><span>{time(intake.arrival_at, intake.station_id)}</span></header>
        <Facts entries={[
          ['供应商', text(intake.supplier_name) || '未填写'], ['来源凭据', text(intake.source_reference) || '未填写'],
          ...(present(intake.count ?? intake.count_value) ? [['记录数量', text(intake.count ?? intake.count_value)] as [string, ReactNode]] : []),
          ...(present(intake.weight_kg) ? [['记录重量（公斤）', text(intake.weight_kg)] as [string, ReactNode]] : []),
        ]} />
      </> }}</Paged></> : <p>未取得放养来源记录。</p>}
    </section>

    <section aria-label="各塘轮次"><h3>各塘轮次</h3>
      {cycles.length ? <Paged id="cycles" scope={scope} label="轮次" items={cycles}>{item => { const cycle = item as Row; return <>
        <header><strong>{pond(cycle)}</strong><span className={['CONFLICT', 'VOIDED'].includes(text(cycle.state)) ? 'batch-trace-warning' : 'batch-trace-status'}>{state(cycle.state, cycleStates)}</span></header>
        <Facts entries={[
          ['开始', time(cycle.opened_at, cycle.station_id)], ['结束', present(cycle.closed_at) ? time(cycle.closed_at, cycle.station_id) : cycle.state === 'OPEN' ? '尚未结束' : '未提供'],
          ['结束依据', present(cycle.close_record_id) ? '已关联结束作业，编号见内部关联资料' : cycle.state === 'OPEN' ? '尚无结束记录' : '未取得结束记录'],
        ]} />
        {Array.isArray(cycle.date_issue_codes) && cycle.date_issue_codes.length > 0 && <p className="batch-trace-warning">{cycle.date_issue_codes.map(code => term(code, '日期事项待核对')).join('；')}</p>}
      </> }}</Paged> : <p>未取得养殖轮次。</p>}
    </section>

    <section aria-label="转塘关系"><h3>转塘关系</h3>
      {edges.length ? <><p className="batch-trace-note">以下为历次转塘记录，包含更正前关系，不代表当前在塘存量。</p><Paged id="edges" scope={scope} label="转塘记录" items={edges}>{item => { const edge = item as Row; return <>
        <div className="batch-trace-route"><strong>{cycleName(edge.from_cycle_id)}</strong><span aria-label="转入">→</span><strong>{cycleName(edge.to_cycle_id)}</strong></div>
        <p className="batch-trace-note">{time(edge.occurred_at, edge.station_id)}</p>
      </> }}</Paged></> : <p>暂无转塘关系记录。</p>}
    </section>

    <section aria-label="结束与恢复依据"><h3>结束与恢复依据</h3>
      {latest ? <><strong>{term(latest.action)}</strong><p>{term(latest.reason_code, '变化原因待核对')}；{time(latest.occurred_at, latest.station_id)}</p></> : <p>{present(batch.last_lifecycle_event_id) ? '最近状态变化的依据未取得。' : '未记录批次结束或恢复事件。'}</p>}
      {events.length > 0 && <details><summary>结束与恢复历史（{events.length} 条{events.some(event => event.action === 'CLOSURE_CONFLICT') ? '，含冲突记录' : ''}）</summary>
        <Paged id="events" scope={scope} label="结束与恢复历史" items={events}>{item => { const event = item as Row; return <><strong>{term(event.action)}</strong><p>{term(event.reason_code, '变化原因待核对')}</p><p className="batch-trace-note">{time(event.occurred_at, event.station_id)}</p>{archiveValue(event.relevant_cycles, 'relevant_cycles')}</> }}</Paged>
      </details>}
    </section>

    <details className="batch-trace-archive"><summary>来源版本与内部关联资料</summary>
      <p className="batch-trace-note">来源解释版本的结束不代表鱼已离塘；原始编号保留在各项资料中。</p>
      {Object.entries(detail).map(([key, entry]) => <details key={key}><summary>{Object.hasOwn(labels, key) ? labels[key] : '其他资料'}{Array.isArray(entry) ? `（${entry.length} 条）` : ''}</summary>{Array.isArray(entry) && entry.length ? <Paged id={'archive.' + key} scope={scope} label={Object.hasOwn(labels, key) ? labels[key] : '其他资料'} items={entry}>{item => archiveValue(item, key)}</Paged> : archiveValue(entry, key)}</details>)}
      <a download="批次追溯原始资料.json" href={'data:application/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(value, null, 2))}>下载原始资料</a>
    </details>
  </div>
}
