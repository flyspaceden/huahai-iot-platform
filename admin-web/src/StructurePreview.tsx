import type { ReactNode } from 'react'
import type { FarmResource } from './farmTypes'
import { ListFrame, Pill, Table, useListView, type TableColumn } from './design'

const text = (value: unknown) => value === null || value === undefined || value === '' ? '未提供' : String(value)
const unitTypes: Record<string, string> = { POND: '塘', COOP: '鸡舍', FIELD: '地块', OTHER: '其他' }

type Line = { id: string; name: string; type: string; station: string; group: string; code: string; area: string; issues: string[] }
const issueColumn: TableColumn<Line> = { key: 'issues', title: '需要留意', minWidth: 150, render: row => row.issues.length ? <Pill tone="warn">{row.issues.join('、')}</Pill> : '' }
/** 出现不止一次的键：找同一批里重复的名称、编号。 */
const repeated = (keys: string[]) => { const once = new Set<string>(), twice = new Set<string>(); keys.forEach(key => (once.has(key) ? twice : once).add(key)); return twice }

function Lines({ id, scope, title, unit, search, columns, lines }: { id: string; scope: string; title: string; unit: string; search: string; columns: TableColumn<Line>[]; lines: Line[] }) {
  const ordered = [...lines].sort((a, b) => Number(!a.issues.length) - Number(!b.issues.length)), flagged = lines.some(row => row.issues.length)
  const list = useListView(ordered, {
    id, scope, text: row => [row.name, row.code, row.station, row.group], natural: '要留意的在前',
    filters: flagged ? { issue: { all: '全部', label: title + '范围', kind: 'chips', of: row => row.issues.length ? 'YES' : null, options: [{ value: 'YES', label: '要留意' }] } } : {},
    sorts: { name: { label: '名称', of: row => row.name } },
  })
  return <section className="structure-preview-list"><h3>{title}</h3><ListFrame list={list} label={title} unit={unit} search={search}>
    <Table label={title} columns={flagged ? [...columns, issueColumn] : columns} rows={list.rows} rowKey="id" list={list} />
  </ListFrame></section>
}

export default function StructurePreview({ value, names, groups, renderDetails }: {
  value: FarmResource
  names: Map<string, string>
  groups: FarmResource[]
  renderDetails: (value: unknown) => ReactNode
}) {
  const additions = value.additions as FarmResource | undefined
  const newGroups = Array.isArray(additions?.groups) ? additions.groups as FarmResource[] : null
  const units = Array.isArray(additions?.units) ? additions.units as FarmResource[] : null
  const updates = Array.isArray(value.updates) ? value.updates : null
  const deletions = Array.isArray(value.deletions) ? value.deletions : null
  const groupDirectory = new Map([...groups, ...(newGroups ?? [])].map(group => [String(group.group_id), group]))
  const name = (id: unknown) => names.get(String(id)) || text(id)
  const scope = String(value.preview_id ?? '')
  const groupKey = (group: FarmResource) => `${group.station_id}|${text(group.name).trim()}`
  const sameGroup = repeated([...groups, ...(newGroups ?? [])].map(groupKey))
  const groupLines = (newGroups ?? []).map((group, index): Line => ({
    id: String(group.group_id ?? index), name: text(group.name), type: '', station: name(group.station_id), group: '', code: text(group.code), area: '',
    issues: [!group.name && '没有名称', group.name && sameGroup.has(groupKey(group)) && '同基地有同名组'].filter(Boolean) as string[],
  }))
  const unitStation = (unit: FarmResource) => unit.station_id ?? groupDirectory.get(String(unit.group_id))?.station_id
  const nameKey = (unit: FarmResource) => `${unit.group_id}|${text(unit.name).trim()}`, codeKey = (unit: FarmResource) => `${unitStation(unit)}|${text(unit.code).trim()}`
  const sameName = repeated((units ?? []).map(nameKey)), sameCode = repeated((units ?? []).filter(unit => unit.code).map(codeKey))
  const unitLines = (units ?? []).map((unit, index): Line => {
    const group = groupDirectory.get(String(unit.group_id))
    return {
      id: String(unit.unit_id ?? index), name: text(unit.name), type: unitTypes[String(unit.unit_type)] || text(unit.unit_type), station: name(unitStation(unit)), group: group ? text(group.name) : name(unit.group_id), code: text(unit.code),
      area: unit.area_value === null || unit.area_value === undefined ? '未提供' : `${text(unit.area_value)} ${text(unit.area_unit)}`,
      issues: [!unit.name && '没有名称', unit.code && sameCode.has(codeKey(unit)) && '编号重复', unit.name && sameName.has(nameKey(unit)) && '同组有同名'].filter(Boolean) as string[],
    }
  })
  const expiry = typeof value.expires_at === 'string' && Number.isFinite(Date.parse(value.expires_at))
    ? new Date(value.expires_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '未确认'
  return <section aria-label="结构变更预览">
    <dl className="farm-facts">
      <div><dt>新增</dt><dd>管理组 {newGroups?.length ?? '未确认'} 个，生产单元 {units?.length ?? '未确认'} 个</dd></div>
      <div><dt>更新</dt><dd>{updates?.length ?? '未确认'} 项</dd></div>
      <div><dt>停用</dt><dd>{deletions?.length ?? '未确认'} 项</dd></div>
      <div><dt>预览版本</dt><dd>{text(value.version)}</dd></div>
      <div><dt>有效期至</dt><dd>{expiry}</dd></div>
    </dl>
    {groupLines.length > 0 && <Lines id="structure.preview.groups" scope={scope} title="新增管理组" unit="个" search="组名、编号、基地" lines={groupLines} columns={[
      { key: 'name', title: '名称', minWidth: 140 }, { key: 'station', title: '所属基地', minWidth: 140 }, { key: 'code', title: '编号', minWidth: 90 }]} />}
    {unitLines.length > 0 && <Lines id="structure.preview.units" scope={scope} title="新增生产单元" unit="个" search="名称、编号、管理组" lines={unitLines} columns={[
      { key: 'name', title: '名称', minWidth: 140 }, { key: 'type', title: '类型', minWidth: 72 }, { key: 'station', title: '所属基地', minWidth: 130 }, { key: 'group', title: '所属管理组', minWidth: 130 }, { key: 'code', title: '编号', minWidth: 80 }, { key: 'area', title: '面积', minWidth: 100 }]} />}
    {updates && updates.length > 0 && <section aria-label="更新明细"><h3>更新明细</h3>{renderDetails(updates)}</section>}
    {deletions && deletions.length > 0 && <section aria-label="停用明细"><h3>停用明细</h3>{renderDetails(deletions)}</section>}
    <details className="farm-audit"><summary>预览编号与完整依据</summary>
      <dl className="farm-facts"><div><dt>计划校验值</dt><dd>{text(value.plan_hash)}</dd></div></dl>
      {renderDetails(value)}
    </details>
  </section>
}
