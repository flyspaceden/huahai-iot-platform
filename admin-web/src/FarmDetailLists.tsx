// 详情抽屉里会变长的内容：塘期、模板版本、单元档案。一条一折、分页看，点开才是完整资料。
import type { ReactNode } from 'react'
import FarmDailyTotals from './FarmDailyTotals'
import { ListFrame, Pill, useListView, type ListSpec, type Tone } from './design'
import { Facts, factText, listTime, plain, str } from './farmDisplay'
import type { FarmResource } from './farmTypes'
import './farmLists.css'

type Row = FarmResource
type Names = Map<string, string>
const listOf = (value: unknown): Row[] => Array.isArray(value) ? value.filter(row => row && typeof row === 'object') as Row[] : []
/** 接口一页没给完、或没说给没给完，都要写明，不冒充全部。 */
function Partial({ value }: { value: { items?: unknown; has_more?: unknown } }) {
  if (!Array.isArray(value?.items)) return <p role="alert">资料未完整读取，请关闭后重新打开。</p>
  return value.has_more === true ? <p role="status" className="boundary-note">记录很多，这里只读到前 {value.items.length} 条。</p> : null
}

function Folds({ rows, spec, label, unit, empty, rowKey, summary, names }: { rows: Row[]; spec: ListSpec<Row>; label: string; unit?: string; empty: string; rowKey: string; summary: (row: Row) => ReactNode; names: Names }) {
  const list = useListView(rows, { size: 10, ...spec })
  return <ListFrame list={list} label={label} unit={unit} empty={empty}><div className="farm-folds">{list.rows.map((row, index) => <details key={str(row[rowKey]) || index}><summary>{summary(row)}</summary><div className="farm-fold-body"><Facts value={row} names={names} /></div></details>)}</div></ListFrame>
}

const cycleTones: Record<string, Tone> = { OPEN: 'ok', CONFLICT: 'crit' }
const cycleSpec = (scope: string, names: Names): ListSpec<Row> => ({
  id: 'farm.cycles', scope, sort: { key: 'opened_at', dir: 'desc' }, filters: { state: { all: '全部状态', of: row => str(row.state), text: value => factText(value, 'state', names) } }, sorts: { opened_at: { label: '开始时间', of: row => str(row.opened_at), first: 'desc' } },
})
const cycleSummary = (names: Names) => (row: Row) => <><strong>{listTime(row.opened_at)} 开始</strong><span>{row.closed_at ? listTime(row.closed_at) + ' 结束' : row.state === 'OPEN' ? '尚未结束' : '结束时间未提供'}</span><Pill tone={cycleTones[str(row.state)] ?? 'neutral'}>{factText(row.state, 'state', names) || '状态待核对'}</Pill></>

export function CycleHistory({ value, scope, names }: { value: { items?: Row[]; has_more?: boolean }; scope: string; names: Names }) {
  return <section aria-label="塘期与结束状态"><Folds rows={listOf(value?.items)} spec={cycleSpec(scope, names)} label="塘期" unit="轮" empty="还没有塘期" rowKey="cycle_id" summary={cycleSummary(names)} names={names} /><Partial value={value} /></section>
}

export function TemplateVersions({ value, scope, names }: { value: { items?: Row[]; has_more?: boolean }; scope: string; names: Names }) {
  const spec: ListSpec<Row> = { id: 'farm.template-versions', scope, sort: { key: 'version', dir: 'desc' }, sorts: { version: { label: '版本', of: row => Number(row.version), first: 'desc' } } }
  return <section aria-label="模板各版本"><Folds rows={listOf(value?.items)} spec={spec} label="模板版本" unit="版" empty="还没有版本" rowKey="version" names={names} summary={row => <><strong>版本 {str(row.version)}</strong>{Array.isArray(row.fields) && <span>{row.fields.length} 个字段</span>}{Boolean(row.created_at) && <span>{listTime(row.created_at)}</span>}</>} /><Partial value={value} /></section>
}

const dossierSections = ['cycles', 'daily_totals', 'discrepancies', 'source_batches', 'source_intakes']
/** 单元档案：先看眼下的情况，历轮、日汇总、差异、来源各自分页，不再从头到尾竖着铺。 */
export function UnitDossier({ value, scope, names }: { value: Row; scope: string; names: Names }) {
  const section = (title: string, children: ReactNode) => <section className="farm-detail-section" aria-label={title}><h3>{title}</h3>{children}</section>
  const daily = value.daily_totals
  return <>
    <Facts value={Object.fromEntries(Object.entries(value).filter(([key]) => !dossierSections.includes(key)))} names={names} />
    {'cycles' in value && section('各轮养殖', <Folds rows={listOf(value.cycles)} spec={cycleSpec(scope, names)} label="塘期" unit="轮" empty="还没有塘期" rowKey="cycle_id" summary={cycleSummary(names)} names={names} />)}
    {'daily_totals' in value && section('按日作业', <FarmDailyTotals value={{ items: daily as Row[], has_more: false }} scope={scope} format={(entry, field) => factText(entry, field, names)} />)}
    {listOf(value.discrepancies).length > 0 && section('没解决的账实差异', <Folds rows={listOf(value.discrepancies)} spec={{ id: 'farm.unit-discrepancies', scope }} label="账实差异" empty="没有要解决的差异" rowKey="discrepancy_id" names={names} summary={row => <><strong>{factText(row.reason_code, 'reason_code', names)}</strong>{plain(row.difference) && <span>差 {plain(row.difference)}</span>}<span>{listTime(row.created_at)}</span></>} />)}
    {listOf(value.source_batches).length > 0 && section('来源批次', <Folds rows={listOf(value.source_batches)} spec={{ id: 'farm.unit-batches', scope }} label="来源批次" unit="批" empty="没有来源批次" rowKey="batch_id" names={names} summary={row => <><strong><Facts value={row.batch_code} names={names} field="batch_code" /></strong><span>{row.status === 'ACTIVE' ? '进行中' : factText(row.status, 'status', names)}</span></>} />)}
    {listOf(value.source_intakes).length > 0 && section('放养来源', <Folds rows={listOf(value.source_intakes)} spec={{ id: 'farm.unit-intakes', scope }} label="放养来源" empty="没有放养来源" rowKey="intake_id" names={names} summary={row => <><strong>{str(row.supplier_name) || '供应商未填写'}</strong><span>{listTime(row.arrival_at)}</span></>} />)}
  </>
}
