// 农事功能里会越积越多的列表。作业、单据、照片等由接口一页一页给；目录和余额一次读全，在网页里筛、排、翻。
import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { farmError, type FarmClient } from './api/farm'
import { Button, compareValues, ListFrame, Pill, Table, useListView, useServerList, type ListModel, type ListOption, type ServerPage, type TableColumn, type Tone } from './design'
import { farmPage } from './farmList'
import MoreMenu, { type MenuItem } from './MoreMenu'
import { materialOptions } from './FarmMaterialSource'
import { destinationName, Facts, factText, listTime, photoCycleNotice, photoDay, photoZone, plain, str, terms } from './farmDisplay'
import type { FarmBootstrap, FarmResource } from './farmTypes'
import './farmLists.css'

type Row = FarmResource
type Open = (row: Row) => void
interface ListProps { client: FarmClient; data: FarmBootstrap; names: Map<string, string>; refresh: number; onOpen: Open }

// ———————————————— 共用的小块 ————————————————
const choose = (codes: string[], words: Record<string, string> = terms): ListOption[] => codes.map(value => ({ value, label: words[value] ?? value }))
const options = (rows: Row[], key: string, label: (row: Row) => string): ListOption[] => rows.map(row => ({ value: str(row[key]), label: label(row) || '名称未填写' })).filter(row => row.value).sort((a, b) => compareValues(a.label, b.label, 'asc'))
const joined = (...parts: unknown[]) => parts.map(str).filter(Boolean).join(' / ')
/** 目录里的名字；没有名字时不拿编号冒充。 */
const known = (names: Map<string, string>, id: unknown) => { const name = names.get(str(id)); return name && name !== str(id) ? name : '' }
const unitWord = (data: FarmBootstrap) => data.units.length && data.units.every(unit => unit.unit_type === 'POND') ? '塘口' : '生产单元'
const placeOptions = (data: FarmBootstrap, rows: Row[], key: string, names: Map<string, string>) => options(rows, key, row => joined(data.stations.length > 1 ? known(names, row.station_id) : '', row.name))
const unitFilter = (data: FarmBootstrap, names: Map<string, string>) => ({ all: '全部' + unitWord(data), options: placeOptions(data, data.units, 'unit_id', names) })
const unitName = (row: Row, names: Map<string, string>, key = 'unit_id') => str(row.unit_name) || known(names, row[key]) || '—'
function lotNames(data: FarmBootstrap) {
  const products = new Map(data.feed_products.map(row => [str(row.product_id), joined(row.brand, row.name)]))
  return new Map(data.feed_lots.map(row => [str(row.lot_id), [products.get(str(row.product_id)), str(row.lot_number)].filter(Boolean).join(' · ')]))
}
const lotFilter = (lots: Map<string, string>) => ({ all: '全部饲料批号', options: [...lots].map(([value, label]) => ({ value, label: label || '批号未填写' })).sort((a, b) => compareValues(a.label, b.label, 'asc')) })
const lotName = (row: Row, lots: Map<string, string>) => lots.get(str(row.lot_id)) || '批号未提供'
const anyTime = (all = '全部时间') => ({ all, kind: 'time' as const })
const opener = (onOpen: Open): TableColumn<Row> => ({ key: '_open', title: '操作', width: 120, render: row => <Button size="sm" onClick={() => onOpen(row)}>查看详情</Button> })
const kg = (value: unknown) => plain(value) || '—'

function Section({ title, heading = true, children }: { title: string; heading?: boolean; children: ReactNode }) {
  return <section className="farm-section" aria-label={title}>{heading && <h2>{title}</h2>}{children}</section>
}

// 一条记录眼下算什么状态：撤销了就只写撤销，否则看复核到哪一步。撤销了的不进这几张列表，筛选里也就不列。
const recordStates: Record<string, [string, Tone]> = { PENDING: ['待复核', 'warn'], NEEDS_CORRECTION: ['需更正', 'crit'], VERIFIED: ['复核无误', 'ok'], EXEMPT: ['已生效', 'ok'], VOIDED: ['已撤销', 'neutral'] }
const stateFilter = { all: '全部状态', options: Object.entries(recordStates).filter(([value]) => value !== 'VOIDED').map(([value, [label]]) => ({ value, label })) }
function RecordState({ row }: { row: Row }) {
  const code = row.effect_status === 'VOIDED' ? 'VOIDED' : str(row.review_status) || (row.effect_status === 'POSTED' ? 'EXEMPT' : '')
  if (!code) return <>—</>
  const [label, tone] = Object.hasOwn(recordStates, code) ? recordStates[code] : ['状态待核对', 'neutral' as Tone]
  return <Pill tone={tone}>{label}</Pill>
}

/** 接口只会按游标给的目录：读全了再在网页里翻。换公司前的结果不会留下来（换公司时整块重挂）。 */
function useEverything(client: FarmClient, path: string, refresh: number) {
  const [state, setState] = useState<{ path: string; rows: Row[] | null; failed: string }>({ path, rows: null, failed: '' }), [round, setRound] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    materialOptions(client, path, controller.signal).then(rows => { if (!controller.signal.aborted) setState({ path, rows, failed: '' }) }).catch(reason => { if (!controller.signal.aborted) setState({ path, rows: null, failed: farmError(reason).replace('领料来源', '资料') }) })
    return () => controller.abort()
  }, [client, path, refresh, round])
  const mine = state.path === path ? state : { rows: null, failed: '' }
  return { rows: mine.rows, trouble: mine.failed ? { failed: mine.failed, retry: () => { setState({ path, rows: null, failed: '' }); setRound(value => value + 1) } } : {} }
}

/** 一页里几张大表分标签看，一次只看一张；和 FarmPanel 配着用，id 前缀要一样。 */
export function FarmTabs<T extends string>({ id, label, tabs, shown, disabled, onPick }: { id: string; label: string; tabs: ReadonlyArray<readonly [T, string]>; shown: T; disabled: boolean; onPick: (key: T) => void }) {
  return <nav className="farm-tabs" aria-label={label}>{tabs.map(([key, text]) => <button key={key} type="button" id={id + '-tab-' + key} aria-controls={id + '-view-' + key} disabled={disabled} aria-current={shown === key ? 'page' : undefined} className={shown === key ? 'active' : ''} onClick={() => onPick(key)}>{text}</button>)}</nav>
}
/** 点到过的分类才去读，读过的留着；没点开的不白读。 */
export function FarmPanel({ active, children, ...rest }: { active: boolean; id: string; 'aria-labelledby': string; children: ReactNode }) {
  const seen = useRef(active); if (active) seen.current = true
  return <div {...rest} hidden={!active}>{seen.current && children}</div>
}

// ———————————————— 作业 ————————————————
const eventTypes = ['FEED', 'STOCK', 'SUPPLEMENT', 'TRANSFER', 'MORTALITY', 'HARVEST', 'OBSERVATION', 'CLOSE_CYCLE']
/** 多少：投喂只写公斤；其余写数量和重量。数量单位跟着单元类型走，认不出就只写数。 */
function eventAmount(row: Row, types: Map<string, string>) {
  if (row.event_type === 'FEED') return plain(row.feed_kg) ? plain(row.feed_kg) + ' 公斤' : '—'
  const type = types.get(str(row.unit_id)), count = plain(row.count), weight = plain(row.weight_kg)
  return [count && (type === 'POND' ? count + ' 尾' : type === 'COOP' ? count + ' 只' : '数量 ' + count), weight && weight + ' 公斤'].filter(Boolean).join(' · ') || '—'
}
const eventColumns = ({ data, names, onOpen }: Pick<ListProps, 'data' | 'names' | 'onOpen'>): TableColumn<Row>[] => {
  const types = new Map(data.units.map(unit => [str(unit.unit_id), str(unit.unit_type)]))
  return [
    { key: 'occurred_at', title: '发生时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'event_type', title: '作业', width: 130, render: row => factText(row.event_type, 'event_type', names) },
    { key: 'unit_name', title: unitWord(data), minWidth: 130, render: row => unitName(row, names) },
    { key: 'amount', title: '多少', minWidth: 150, render: row => eventAmount(row, types) },
    { key: 'note', title: '备注', minWidth: 140, truncate: true },
    { key: 'state', title: '状态', width: 120, render: row => <RecordState row={row} /> },
    opener(onOpen),
  ]
}
export function FarmEvents(props: ListProps) {
  const { client, data, names, refresh } = props, company = data.organization.organization_id
  const list = useServerList({
    id: 'farm.events', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/production/events')),
    filters: { event_type: { all: '全部作业', options: choose(eventTypes) }, unit_id: unitFilter(data, names), review_status: stateFilter, time: anyTime() },
    sorts: { occurred_at: { label: '发生时间', first: 'desc' }, unit_name: { label: unitWord(data) }, event_type: { label: '作业' } }, sort: { key: 'occurred_at', dir: 'desc' },
  })
  return <Section title="逐次作业" heading={false}><ListFrame list={list} label="作业" search="塘名、地块名、备注" empty="还没有作业记录"><Table label="逐次作业" columns={eventColumns(props)} rows={list.rows} rowKey="record_id" list={list} /></ListFrame></Section>
}
/** 概览只放最近 10 条，要找别的去“批次与作业”。 */
export function RecentEvents({ onAll, ...props }: ListProps & { onAll: () => void }) {
  const { client, data, refresh } = props, company = data.organization.organization_id
  const read = farmPage<Row>(client, client.organizationPath(company, '/production/events'))
  const list = useServerList({ id: 'farm.recent', scope: company, refresh, message: farmError, load: query => read({ ...query, limit: 10, offset: 0 }) })
  const short: ListModel = { ...list, total: undefined, all: undefined, hasMore: false }
  return <Section title="最近作业"><ListFrame list={short} label="作业" empty="还没有作业记录" end={<Button size="sm" onClick={onAll}>查看全部作业</Button>}><Table label="最近作业" columns={eventColumns(props)} rows={list.rows.slice(0, 10)} rowKey="record_id" /></ListFrame></Section>
}

// ———————————————— 批次 ————————————————
const batchStates: Record<string, [string, Tone]> = { ACTIVE: ['进行中', 'ok'], COMPLETED: ['已结束', 'neutral'], PLANNED: ['待开始', 'info'], CANCELLED: ['已取消', 'neutral'], CONFLICT: ['有冲突', 'crit'] }
export function FarmBatches({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id
  const species = (row: Row) => known(names, row.species_id) || str(row.species) || '—'
  const list = useServerList({
    id: 'farm.batches', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/batches')),
    filters: {
      status: { all: '全部', label: '状态', kind: 'chips', options: Object.entries(batchStates).map(([value, [label]]) => ({ value, label })) },
      unit_id: unitFilter(data, names), species_id: { all: '全部物种', options: options(data.species, 'species_id', row => str(row.name)) }, time: anyTime('全部开始日期'),
    },
    sorts: { batch_code: { label: '批次号' }, start_date: { label: '开始日期', first: 'desc' }, end_date: { label: '结束日期', first: 'desc' } }, sort: { key: 'start_date', dir: 'desc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'batch_code', title: '批次号', minWidth: 200, render: row => <Facts value={row.batch_code} names={names} field="batch_code" /> },
    { key: 'species_id', title: '物种', minWidth: 120, render: species },
    { key: 'start_date', title: '开始日期', width: 130, render: row => str(row.start_date) || '—' },
    { key: 'end_date', title: '结束日期', width: 130, render: row => str(row.end_date) || '—' },
    { key: 'status', title: '状态', width: 110, render: row => { const code = row.lifecycle_issue_state === 'CLOSURE_CONFLICT' ? 'CONFLICT' : str(row.status), [label, tone] = Object.hasOwn(batchStates, code) ? batchStates[code] : ['状态待核对', 'neutral' as Tone]; return <Pill tone={tone}>{label}</Pill> } },
    opener(onOpen),
  ]
  return <Section title="批次追溯" heading={false}><ListFrame list={list} label="批次" unit="批" search="批次号、品种" empty="还没有批次"><Table label="批次追溯" columns={columns} rows={list.rows} rowKey="batch_id" list={list} /></ListFrame></Section>
}

// ———————————————— 仓库 ————————————————
export function InventoryBalances({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id, lots = lotNames(data)
  const { rows, trouble } = useEverything(client, client.organizationPath(company, '/inventory/balances'), refresh)
  const warehouse = (row: Row) => known(names, row.warehouse_id) || '仓库名称未提供', quantity = (row: Row) => str(row.quantity_kg) === '' ? null : Number(row.quantity_kg)
  const list = useListView(rows, {
    id: 'farm.balances', scope: company, text: row => [warehouse(row), lotName(row, lots)],
    filters: {
      left: { all: '全部', label: '余量', kind: 'chips', of: row => { const left = quantity(row); return left == null ? null : left < 0 ? 'over' : left > 0 ? 'yes' : 'none' }, options: [{ value: 'yes', label: '还有料' }, { value: 'over', label: '账面为负' }, { value: 'none', label: '已用完' }] },
      warehouse: { all: '全部仓库', of: row => str(row.warehouse_id), text: id => known(names, id) || '仓库名称未提供' },
    },
    sorts: { warehouse_id: { label: '仓库', of: row => warehouse(row) + ' ' + lotName(row, lots) }, lot_id: { label: '饲料批号', of: row => lotName(row, lots) }, quantity_kg: { label: '公斤', of: quantity, first: 'desc' } }, sort: { key: 'warehouse_id', dir: 'asc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'warehouse_id', title: '仓库', minWidth: 160, render: warehouse },
    { key: 'lot_id', title: '饲料批号', minWidth: 220, render: row => lotName(row, lots) },
    { key: 'quantity_kg', title: '公斤', width: 130, align: 'right', render: row => kg(row.quantity_kg) },
    opener(onOpen),
  ]
  return <Section title="仓库账面余额" heading={false}><ListFrame list={{ ...list, ...trouble }} label="库存" search="仓库、饲料、批号" empty="还没有库存"><Table label="仓库账面余额" columns={columns} rows={list.rows} rowKey={row => str(row.warehouse_id) + ':' + str(row.lot_id)} list={list} rowTone={row => (quantity(row) ?? 0) < 0 ? 'crit' : undefined} /></ListFrame></Section>
}
export function InventoryDocuments({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id
  const list = useServerList({
    id: 'farm.documents', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/inventory/documents')),
    filters: {
      document_type: { all: '全部单据', options: ['PURCHASE', 'TRANSFER', 'ISSUE', 'RETURN'].map(value => ({ value, label: factText(value, 'document_type', names) })) },
      warehouse_id: { all: '全部仓库', options: placeOptions(data, data.warehouses, 'warehouse_id', names) }, lot_id: lotFilter(lotNames(data)), review_status: stateFilter, time: anyTime(),
    },
    sorts: { occurred_at: { label: '发生时间', first: 'desc' }, document_type: { label: '单据' } }, sort: { key: 'occurred_at', dir: 'desc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'occurred_at', title: '发生时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'document_type', title: '单据', width: 110, render: row => factText(row.document_type, 'document_type', names) },
    { key: 'feed_name', title: '饲料', minWidth: 160, render: row => str(row.feed_name) || '—' },
    { key: 'quantity_kg', title: '公斤', width: 110, align: 'right', render: row => kg(row.quantity_kg) },
    { key: 'warehouse_name', title: '仓库', minWidth: 140, render: row => str(row.warehouse_name) || '—' },
    { key: 'state', title: '状态', width: 120, render: row => <RecordState row={row} /> },
    opener(onOpen),
  ]
  return <Section title="仓库单据" heading={false}><ListFrame list={list} label="单据" unit="张" empty="还没有仓库单据"><Table label="仓库单据" columns={columns} rows={list.rows} rowKey="record_id" list={list} /></ListFrame></Section>
}
const materialFilters = (data: FarmBootstrap, names: Map<string, string>) => ({ unit_id: unitFilter(data, names), group_id: { all: '全部管理组', options: placeOptions(data, data.groups, 'group_id', names) }, lot_id: lotFilter(lotNames(data)), time: anyTime() })
export function MaterialIssues({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id, lots = lotNames(data)
  const list = useServerList({
    id: 'farm.issues', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/material-issues')), filters: materialFilters(data, names),
    sorts: { occurred_at: { label: '领料时间', first: 'desc' }, quantity_kg: { label: '公斤', first: 'desc' } }, sort: { key: 'occurred_at', dir: 'desc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'occurred_at', title: '领料时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'recipient', title: '给谁', minWidth: 160, render: row => known(names, row.recipient_unit_id) || known(names, row.recipient_group_id) || '领用位置未提供' },
    { key: 'lot_id', title: '饲料批号', minWidth: 220, render: row => lotName(row, lots) },
    { key: 'from_warehouse_id', title: '发出仓库', minWidth: 140, render: row => known(names, row.from_warehouse_id) || '—' },
    { key: 'quantity_kg', title: '公斤', width: 110, align: 'right', render: row => kg(row.quantity_kg) },
    opener(onOpen),
  ]
  return <Section title="领料来源" heading={false}><ListFrame list={list} label="领料" empty="还没有领料记录"><Table label="领料来源" columns={columns} rows={list.rows} rowKey="line_id" list={list} /></ListFrame></Section>
}
export function MaterialAllocations({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id, lots = lotNames(data)
  const list = useServerList({
    id: 'farm.allocations', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/material-allocations')), filters: materialFilters(data, names),
    sorts: { occurred_at: { label: '分料时间', first: 'desc' }, quantity_kg: { label: '公斤', first: 'desc' } }, sort: { key: 'occurred_at', dir: 'desc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'occurred_at', title: '分料时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'from_group_id', title: '从哪个组', minWidth: 140, render: row => known(names, row.from_group_id) || '—' },
    { key: 'to_unit_id', title: '分给', minWidth: 140, render: row => known(names, row.to_unit_id) || '—' },
    { key: 'lot_id', title: '饲料批号', minWidth: 220, render: row => lotName(row, lots) },
    { key: 'quantity_kg', title: '公斤', width: 110, align: 'right', render: row => kg(row.quantity_kg) },
    opener(onOpen),
  ]
  return <Section title="组分料记录" heading={false}><ListFrame list={list} label="分料" empty="还没有分料记录"><Table label="组分料记录" columns={columns} rows={list.rows} rowKey="allocation_id" list={list} /></ListFrame></Section>
}
export function MaterialDestinations({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id, lots = lotNames(data), path = client.organizationPath(company, '/material-destination-summary')
  const list = useServerList({
    id: 'farm.destinations', scope: company, refresh, message: farmError, load: (query): Promise<ServerPage<Row> & { withheld?: number }> => farmPage<Row>(client, path)(query),
    filters: { unused: { all: '全部', label: '剩余', kind: 'chips', options: [{ value: 'yes', label: '还有剩的' }, { value: 'over', label: '用超了的' }] }, ...materialFilters(data, names) },
    sorts: { occurred_at: { label: '领料时间', first: 'desc' }, issued_kg: { label: '领了', first: 'desc' }, unused_kg: { label: '还剩', first: 'desc' } }, sort: { key: 'occurred_at', dir: 'desc' },
  })
  const withheld = Number(list.data?.withheld ?? 0)
  const amount = (key: string, title: string): TableColumn<Row> => ({ key, title, width: 110, align: 'right', render: row => kg(row[key]) })
  const columns: TableColumn<Row>[] = [
    { key: 'occurred_at', title: '领料时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'destination_name', title: '领用位置', minWidth: 150, render: row => destinationName(row, names) },
    { key: 'lot_id', title: '饲料批号', minWidth: 200, render: row => lotName(row, lots) },
    amount('issued_kg', '领了'), amount('used_kg', '用了'), amount('returned_kg', '退了'), amount('unused_kg', '还剩'), amount('unallocated_kg', '组未分配'),
    opener(onOpen),
  ]
  return <Section title="领用去向" heading={false}>
    {withheld > 0 && <p className="farm-list-note" role="note">这一页另有 {withheld} 条牵涉你没有权限查看的塘或地块，没有列出。</p>}
    <ListFrame list={list} label="领用去向" empty={withheld ? '这一页没有你能查看的领用去向' : '还没有领料记录'}><Table label="领用去向" columns={columns} rows={list.rows} rowKey="issue_line_id" list={list} rowTone={row => Number(row.unused_kg) < 0 ? 'crit' : undefined} /></ListFrame>
  </Section>
}
/** 仓库、饲料产品档案：目录已经在网页里。每行的按钮由页面给（带版本号，防止互相覆盖）。 */
export function FarmCatalog({ kind, data, names, actions }: { kind: 'warehouses' | 'feed-products'; data: FarmBootstrap; names: Map<string, string>; actions: (row: Row) => ReactNode }) {
  const stock = kind === 'warehouses', title = stock ? '仓库档案' : '饲料产品档案', name = (row: Row) => joined(stock ? '' : row.brand, row.name)
  const state = (row: Row) => row.status === 'ACTIVE' ? '在用' : row.status === 'INACTIVE' ? '已停用' : '状态待核对'
  const more = (row: Row) => stock ? joined(factText(row.warehouse_type, 'warehouse_type', names), known(names, row.station_id)) : str(row.specification)
  const list = useListView(stock ? data.warehouses : data.feed_products, {
    id: 'farm.catalog.' + kind, scope: data.organization.organization_id, text: row => [name(row), more(row)],
    filters: { status: { all: '全部', label: '状态', kind: 'chips', of: state, options: choose(['在用', '已停用']) } },
    sorts: { name: { label: '名称', of: name }, status: { label: '状态', of: state } }, sort: { key: 'name', dir: 'asc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'name', title: '名称', minWidth: 200, render: name }, { key: 'more', title: stock ? '类型' : '规格', minWidth: 140, render: row => more(row) || '—' },
    { key: 'status', title: '状态', width: 120, render: row => <Pill tone={row.status === 'ACTIVE' ? 'ok' : 'neutral'}>{state(row)}</Pill> },
    { key: '_actions', title: '操作', minWidth: 260, render: row => <div className="farm-row-actions">{actions(row)}</div> },
  ]
  return <><h3>{title}</h3><ListFrame list={list} label={stock ? '仓库' : '饲料产品'} unit="个" search={stock ? '仓库名称' : '品牌、产品名称'} empty={stock ? '还没有仓库' : '还没有饲料产品'}><Table label={title} columns={columns} rows={list.rows} rowKey={stock ? 'warehouse_id' : 'product_id'} list={list} /></ListFrame></>
}

// ———————————————— 照片 ————————————————
export function FarmPhotos({ client, data, names, refresh, onOpen, unassigned = false }: ListProps & { unassigned?: boolean }) {
  const company = data.organization.organization_id
  const list = useServerList({
    id: 'farm.photos', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/photos')),
    initial: unassigned ? { filters: { assignment_state: 'UNASSIGNED' } } : undefined,
    filters: {
      assignment_state: { all: '全部归档状态', options: choose(['UNASSIGNED', 'ASSIGNED', 'RETRACTED']) }, category_code: { all: '全部类别', options: choose(['NORMAL', 'ABNORMAL', 'FEED', 'MORTALITY', 'OTHER']) },
      unit_id: unitFilter(data, names), time: anyTime('全部拍摄日'), capture_date: { all: '日期不限', label: '拍摄日期是否已知', options: [{ value: 'UNKNOWN', label: '拍摄日期未知' }] },
    },
    sorts: { created_at: { label: '登记时间', first: 'desc' }, capture_at: { label: '拍摄时间', first: 'desc' } }, sort: { key: 'created_at', dir: 'desc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'capture_at', title: '基地拍摄日', width: 150, render: row => <><span>{photoDay(row)}</span><span className="farm-cell-sub">{photoZone(row)}</span></> },
    { key: 'unit_name', title: unitWord(data), minWidth: 130, render: row => unitName(row, names) },
    { key: 'category_code', title: '类别', width: 110, render: row => factText(row.category_code, 'category_code', names) || '—' },
    { key: 'note', title: '备注', minWidth: 160, truncate: true },
    { key: 'assignment_state', title: '归档状态', minWidth: 150, render: row => { const notice = photoCycleNotice(row); return <><span>{factText(row.assignment_state, 'assignment_state', names) || '—'}</span>{notice ? <span className="farm-cell-warn">{notice}</span> : row.assignment_state === 'UNIT_ONLY' && <span className="farm-cell-sub">不关联养殖轮次</span>}</> } },
    opener(onOpen),
  ]
  return <Section title="照片" heading={false}><ListFrame list={list} label="照片" unit="张" search="塘名、地块名、备注" sortable empty="还没有照片"><Table label="照片" columns={columns} rows={list.rows} rowKey="photo_id" list={list} /></ListFrame></Section>
}

// ———————————————— 复核与差异 ————————————————
export function ReviewQueue({ client, data, names, refresh, onOpen }: ListProps) {
  const company = data.organization.organization_id
  const kindName = (value: unknown) => value === 'ALLOCATION' ? '分给各塘' : value === 'PHOTO' ? '照片' : factText(value, 'record_kind', names)
  const list = useServerList({
    id: 'farm.reviews', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/review-queue')),
    filters: { record_kind: { all: '全部类型', options: [...eventTypes, 'PURCHASE', 'WAREHOUSE_TRANSFER', 'ISSUE', 'RETURN', 'ALLOCATION', 'PHOTO'].map(value => ({ value, label: kindName(value) })) }, unit_id: unitFilter(data, names), time: anyTime() },
    sorts: { received_at: { label: '提交时间' }, occurred_at: { label: '发生时间', first: 'desc' } }, sort: { key: 'received_at', dir: 'asc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'received_at', title: '提交时间', width: 160, render: row => listTime(row.received_at) },
    { key: 'record_kind', title: '类型', width: 130, render: row => kindName(row.record_kind) },
    { key: 'unit_name', title: unitWord(data), minWidth: 140, render: row => unitName(row, names) },
    { key: 'submitted_by_name', title: '提交人', minWidth: 110, render: row => str(row.submitted_by_name) || '—' },
    { key: 'occurred_at', title: '发生时间', width: 160, render: row => listTime(row.occurred_at) },
    { key: 'state', title: '状态', width: 110, render: row => <RecordState row={row} /> },
    opener(onOpen),
  ]
  return <Section title="待事后复核" heading={false}><ListFrame list={list} label="待复核记录" search="塘名、地块名、提交人" empty="没有等着复核的记录"><Table label="待事后复核" columns={columns} rows={list.rows} rowKey="record_id" list={list} /></ListFrame></Section>
}
const materialReasons = ['WAREHOUSE_BALANCE_NEGATIVE', 'MATERIAL_USE_EXCEEDS_ISSUE', 'ALLOCATION_EXCEEDS_ISSUE', 'MATERIAL_USE_EXCEEDS_ALLOCATION']
const reasons = ['UNIT_BALANCE_NEGATIVE', 'TRANSFER_QUANTITY_MISMATCH', 'CYCLE_CLOSED_WITH_RECORDED_BALANCE', 'REVERSED_SOURCE_BALANCE_NEGATIVE', ...materialReasons, 'SOURCE_BINDING_CHANGED', 'FEED_BEFORE_ISSUE', 'FEED_BEFORE_ALLOCATION', 'EVENT_BEFORE_CYCLE_START', 'EVENT_AFTER_CYCLE_END', 'CYCLE_START_AFTER_END', 'CYCLE_DATE_OVERLAP', 'INITIAL_SOURCE_VOIDED_WITH_DOWNSTREAM_FACTS', 'INITIAL_STOCK_SOURCE_REMOVED_WITH_FACTS', 'INITIAL_TRANSFER_SOURCE_REMOVED_WITH_FACTS', 'DOWNSTREAM_LINEAGE_SOURCE_CHANGED', 'LATE_DESTINATION_REOPENED', 'CLOSE_BASIS_REVOKED', 'CLOSURE_CONFLICT']
export function Discrepancies({ client, data, names, refresh, onOpen, heading = true }: ListProps & { heading?: boolean }) {
  const company = data.organization.organization_id
  const list = useServerList({
    id: 'farm.discrepancies', scope: company, refresh, message: farmError, load: farmPage<Row>(client, client.organizationPath(company, '/discrepancies')), initial: { filters: { status: 'OPEN' } },
    filters: { status: { all: '全部', label: '状态', kind: 'chips', options: [{ value: 'OPEN', label: '没解决' }, { value: 'RESOLVED', label: '已解决' }] }, reason_code: { all: '全部问题', options: choose(reasons) }, time: anyTime() },
    sorts: { created_at: { label: '发现时间', first: 'desc' }, difference: { label: '差多少', first: 'desc' } }, sort: { key: 'created_at', dir: 'desc' },
  })
  // 一打开就只看没解决的：这不算用户自己筛的，不提示“清空筛选”
  const asOpened = list.filters.every(filter => filter.value === (filter.key === 'status' ? 'OPEN' : ''))
  const shown: ListModel = asOpened ? { ...list, active: false } : list
  const columns: TableColumn<Row>[] = [
    { key: 'created_at', title: '发现时间', width: 160, render: row => listTime(row.created_at) },
    { key: 'reason_code', title: '什么问题', minWidth: 220, render: row => factText(row.reason_code, 'reason_code', names) },
    { key: 'difference', title: '差多少', width: 130, align: 'right', render: row => plain(row.difference) ? plain(row.difference) + (materialReasons.includes(str(row.reason_code)) ? ' 公斤' : '') : '—' },
    { key: 'status', title: '状态', width: 120, render: row => <Pill tone={row.status === 'OPEN' ? 'warn' : row.status === 'RESOLVED' ? 'ok' : 'neutral'}>{row.status === 'OPEN' ? '没解决' : row.status === 'RESOLVED' ? '已解决' : '状态待核对'}</Pill> },
    opener(onOpen),
  ]
  return <Section title="账实差异" heading={heading}><ListFrame list={shown} label="账实差异" always empty={asOpened ? '没有要解决的差异' : '还没有账实差异'}><Table label="账实差异" columns={columns} rows={list.rows} rowKey={row => str(row.discrepancy_id) || str(row.record_id)} list={list} /></ListFrame></Section>
}

// ———————————————— 任务 ————————————————
export function FarmJobs({ client, data, names, refresh, onOpen, kind }: ListProps & { kind: 'document' | 'counting' }) {
  const company = data.organization.organization_id, pdf = kind === 'document', title = pdf ? 'PDF整理任务' : '点数任务'
  const list = useServerList({
    id: 'farm.jobs.' + kind, scope: company, refresh, message: farmError, size: 10, load: farmPage<Row>(client, client.organizationPath(company, `/${kind}-jobs`)),
    filters: { state: { all: '全部', label: '状态', kind: 'chips', options: choose(['QUEUED', 'RUNNING', 'SUCCEEDED', 'FAILED']) } }, sorts: { created_at: { label: '创建时间', first: 'desc' } }, sort: { key: 'created_at', dir: 'desc' },
  })
  const tones: Record<string, Tone> = { SUCCEEDED: 'ok', FAILED: 'crit', RUNNING: 'info' }
  const columns: TableColumn<Row>[] = [
    { key: 'created_at', title: '创建时间', width: 160, render: row => listTime(row.created_at) },
    pdf ? { key: 'name', title: '文件名', minWidth: 200, render: row => str(row.name) || '—' } : { key: 'result', title: '结果', minWidth: 200, render: row => row.result == null ? '—' : <Facts value={row.result} names={names} field="result" /> },
    { key: 'state', title: '状态', width: 120, render: row => <Pill tone={tones[str(row.state)] ?? 'neutral'}>{factText(row.state, 'state', names) || '—'}</Pill> },
    { key: 'error_code', title: '失败原因', minWidth: 160, render: row => str(row.error_code) ? factText(row.error_code, 'error_code', names) : '—' },
    opener(onOpen),
  ]
  return <Section title={title}><ListFrame list={list} label={title} unit="个" empty={'还没有' + title}><Table label={title} columns={columns} rows={list.rows} rowKey="job_id" list={list} /></ListFrame></Section>
}

// ———————————————— 物种与模板 ————————————————
export function SpeciesList({ client, data, names, refresh, onOpen, actions }: ListProps & { actions?: ReactNode }) {
  const company = data.organization.organization_id, { rows, trouble } = useEverything(client, client.organizationPath(company, '/species'), refresh)
  const text = (row: Row, key: string) => factText(row[key], key, names)
  const list = useListView(rows, {
    id: 'farm.species', scope: company, text: row => [str(row.name), str(row.code), text(row, 'category'), text(row, 'status')], filters: { category: { all: '全部类别', of: row => str(row.category), text: value => factText(value, 'category', names) } },
    sorts: { name: { label: '名称', of: row => str(row.name) }, category: { label: '类别', of: row => text(row, 'category') }, status: { label: '状态', of: row => text(row, 'status') } }, sort: { key: 'name', dir: 'asc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'name', title: '名称', minWidth: 160 }, { key: 'category', title: '类别', width: 120, render: row => text(row, 'category') || '—' }, { key: 'quantity_unit', title: '数量单位', width: 120, render: row => str(row.quantity_unit) || '—' },
    { key: 'status', title: '状态', width: 120, render: row => text(row, 'status') || '—' }, opener(onOpen),
  ]
  return <Section title="物种目录"><ListFrame list={{ ...list, ...trouble }} label="物种" unit="种" search="名称、编号、类别" end={actions} empty="还没有物种"><Table label="物种目录" columns={columns} rows={list.rows} rowKey="species_id" list={list} /></ListFrame></Section>
}
export function TemplateList({ client, data, names, refresh, onOpen, actions }: ListProps & { actions?: ReactNode }) {
  const company = data.organization.organization_id, { rows, trouble } = useEverything(client, client.organizationPath(company, '/templates'), refresh)
  const species = (row: Row) => known(names, row.species_id), state = (row: Row) => factText(row.status, 'status', names)
  const list = useListView(rows, {
    id: 'farm.templates', scope: company, text: row => [str(row.name), species(row), state(row)], filters: { species: { all: '全部物种', of: row => species(row) } },
    sorts: { name: { label: '名称', of: row => str(row.name) }, species_id: { label: '物种', of: species }, status: { label: '状态', of: state } }, sort: { key: 'name', dir: 'asc' },
  })
  const columns: TableColumn<Row>[] = [
    { key: 'name', title: '名称', minWidth: 180 }, { key: 'species_id', title: '物种', minWidth: 120, render: row => species(row) || '不限' }, { key: 'current_version', title: '当前版本', width: 110, align: 'right' },
    { key: 'status', title: '状态', width: 120, render: row => state(row) || '—' }, opener(onOpen),
  ]
  return <Section title="物种字段模板"><ListFrame list={{ ...list, ...trouble }} label="模板" unit="个" search="模板名称、物种" end={actions} empty="还没有字段模板"><Table label="物种字段模板" columns={columns} rows={list.rows} rowKey="template_id" list={list} /></ListFrame></Section>
}

// ———————————————— 每口塘一行 ————————————————
function useUnits(data: FarmBootstrap, names: Map<string, string>, id: string) {
  // 目录按随机编号给，这里先按基地、名称排好
  const place = (row: Row) => joined(known(names, row.station_id), known(names, row.group_id))
  const units = useMemo(() => [...data.units].sort((a, b) => compareValues(known(names, a.station_id), known(names, b.station_id), 'asc') || compareValues(str(a.name), str(b.name), 'asc')), [data.units, data.stations]) // eslint-disable-line react-hooks/exhaustive-deps
  const list = useListView(units, {
    id, scope: data.organization.organization_id, natural: '按基地和名称', text: row => [str(row.name), str(row.code), place(row)],
    filters: {
      station: { all: '全部基地', of: row => str(row.station_id), text: value => known(names, value) || '基地未命名' }, group: { all: '全部管理组', of: row => str(row.group_id), text: value => known(names, value) || '管理组未命名' },
      status: { all: '全部状态', of: row => str(row.status), options: choose(['ACTIVE', 'INACTIVE'], { ACTIVE: '在用', INACTIVE: '已停用' }) },
    },
    sorts: { name: { label: '名称', of: row => str(row.name) }, place: { label: '基地和管理组', of: place } },
  })
  const base: TableColumn<Row>[] = [
    { key: 'place', title: '基地和管理组', minWidth: 180, render: row => place(row) || '—' },
    { key: 'status', title: '状态', width: 100, render: row => row.status === 'INACTIVE' ? <Pill>已停用</Pill> : row.status === 'ACTIVE' ? <Pill tone="ok">在用</Pill> : '—' },
  ]
  return { list, base, place }
}
export function UnitRecords({ data, names, onDaily, onCycles }: { data: FarmBootstrap; names: Map<string, string>; onDaily: Open; onCycles: Open }) {
  const { list, base } = useUnits(data, names, 'farm.unit-records'), word = unitWord(data)
  const columns: TableColumn<Row>[] = [
    { key: 'name', title: word, minWidth: 150, render: row => str(row.name) || '名称未填写' }, ...base,
    { key: '_actions', title: '操作', width: 260, render: row => <div className="farm-row-actions"><Button size="sm" aria-label={'日汇总：' + str(row.name)} onClick={() => onDaily(row)}>日汇总</Button><Button size="sm" aria-label={'塘期与结束状态：' + str(row.name)} onClick={() => onCycles(row)}>塘期与结束状态</Button></div> },
  ]
  return <Section title="日汇总与塘期" heading={false}><ListFrame list={list} label={word} unit="个" search="名称、编号" empty={'还没有' + word}><Table label="日汇总与塘期" columns={columns} rows={list.rows} rowKey="unit_id" list={list} /></ListFrame></Section>
}
/** 左边基地和管理组，点一组右边只列这组；每个单元一行，常用的一个操作直接点，其余收进“更多”。 */
type RowAct = MenuItem | false | null
const acts = (all: RowAct[]) => all.filter((item): item is MenuItem => !!item)
const textAct = (item: MenuItem, name: string, text = item.label) => <Button key={item.label} variant="text" size="sm" disabled={item.disabled} aria-label={item.label + '：' + name} onClick={item.onSelect}>{text}</Button>
export function FarmStructure({ data, names, tools, stationActions, groupActions, unitActions, onOpen }: { data: FarmBootstrap; names: Map<string, string>; tools: ReactNode; stationActions: (row: Row) => RowAct[]; groupActions: (row: Row) => RowAct[]; unitActions: (row: Row) => RowAct[]; onOpen: Open }) {
  const { list, place } = useUnits(data, names, 'farm.structure'), group = list.filters.find(filter => filter.key === 'group')!
  const sizes = new Map<string, number>(); for (const unit of data.units) sizes.set(str(unit.group_id), (sizes.get(str(unit.group_id)) ?? 0) + 1)
  const groupRow = (row: Row) => {
    const id = str(row.group_id), size = sizes.get(id) ?? 0, picked = group.value === id
    return <li className="farm-group-pick" key={id}><Button className="farm-btn-wrap" variant={picked ? 'primary' : 'text'} size="sm" aria-pressed={picked} disabled={!size} onClick={() => group.set(picked ? '' : id)}>{str(row.name)}（{size}）</Button>{acts(groupActions(row)).map(item => textAct(item, str(row.name), '编辑'))}</li>
  }
  return <div className="farm-structure">
    <aside>{data.stations.map(station => <section key={str(station.station_id)}><header className="farm-base-head"><strong>{str(station.name)}</strong>{acts(stationActions(station)).map(item => textAct(item, str(station.name)))}</header><ul>{data.groups.filter(row => row.station_id === station.station_id).sort((a, b) => compareValues(str(a.name), str(b.name), 'asc')).map(groupRow)}</ul></section>)}</aside>
    <section>{tools}<ListFrame list={list} label="生产单元" unit="个" search="名称、编号" sortable empty="还没有生产单元"><ul className="farm-units" aria-label="生产单元">{list.rows.map(row => {
      const [first, ...rest] = acts(unitActions(row)), name = str(row.name) || '名称未填写'
      return <li key={str(row.unit_id)}>
        <Button className="farm-btn-wrap" variant="text" size="sm" onClick={() => onOpen(row)}>{name}</Button>
        <span>{[factText(row.unit_type, 'unit_type', names), place(row)].filter(Boolean).join(' · ') || '—'}</span>
        {row.status === 'INACTIVE' && <Pill>已停用</Pill>}
        <div className="farm-units__acts">{first && <Button size="sm" disabled={first.disabled} aria-label={first.label + '：' + name} onClick={first.onSelect}>{first.label}</Button>}{!!rest.length && <MoreMenu label={'更多：' + name} items={rest} />}</div>
      </li>
    })}</ul></ListFrame></section>
  </div>
}
