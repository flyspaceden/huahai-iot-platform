import type { ReactNode } from 'react'
import type { FarmResource } from './farmTypes'

const text = (value: unknown) => value === null || value === undefined || value === '' ? '未提供' : String(value)
const unitTypes: Record<string, string> = { POND: '塘', COOP: '鸡舍', FIELD: '地块', OTHER: '其他' }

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
    {newGroups && newGroups.length > 0 && <div className="table-frame"><table>
      <caption>新增管理组</caption>
      <thead><tr><th>名称</th><th>所属基地</th><th>编号</th></tr></thead>
      <tbody>{newGroups.map((group, index) => <tr key={String(group.group_id ?? index)}>
        <td data-label="名称">{text(group.name)}</td><td data-label="所属基地">{name(group.station_id)}</td><td data-label="编号">{text(group.code)}</td>
      </tr>)}</tbody>
    </table></div>}
    {units && units.length > 0 && <div className="table-frame"><table>
      <caption>新增生产单元</caption>
      <thead><tr><th>名称</th><th>类型</th><th>所属基地</th><th>所属管理组</th><th>编号</th><th>面积</th></tr></thead>
      <tbody>{units.map((unit, index) => {
        const group = groupDirectory.get(String(unit.group_id))
        return <tr key={String(unit.unit_id ?? index)}>
          <td data-label="名称">{text(unit.name)}</td><td data-label="类型">{unitTypes[String(unit.unit_type)] || text(unit.unit_type)}</td>
          <td data-label="所属基地">{name(unit.station_id ?? group?.station_id)}</td><td data-label="所属管理组">{group ? text(group.name) : name(unit.group_id)}</td>
          <td data-label="编号">{text(unit.code)}</td><td data-label="面积">{unit.area_value === null || unit.area_value === undefined ? '未提供' : `${text(unit.area_value)} ${text(unit.area_unit)}`}</td>
        </tr>
      })}</tbody>
    </table></div>}
    {updates && updates.length > 0 && <section aria-label="更新明细"><h3>更新明细</h3>{renderDetails(updates)}</section>}
    {deletions && deletions.length > 0 && <section aria-label="停用明细"><h3>停用明细</h3>{renderDetails(deletions)}</section>}
    <details className="farm-audit"><summary>预览编号与完整依据</summary>
      <dl className="farm-facts"><div><dt>计划校验值</dt><dd>{text(value.plan_hash)}</dd></div></dl>
      {renderDetails(value)}
    </details>
  </section>
}
