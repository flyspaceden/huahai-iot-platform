import { EmptyState, ListFrame, useListView } from '../design'
import type { Catalog, MatrixGroup } from './insurers.api'
import { byName, unitTypeLabel } from './model'

/** 按塘看：行按“公司 › 基地”分组，列是九类；实心点 = 现在能看，空心圈 = 授权还没到开始日期。表格在自己的框里横向滚动。 */
export default function GrantMatrix({ groups, catalog, scope }: { groups: MatrixGroup[]; catalog: Catalog; /** 哪家保险公司。 */ scope?: string }) {
  const rows = groups.flatMap(group => byName(group.units).map(unit => ({ group, unit })))
  const companies = new Map(groups.map(group => [group.organization.id, group.organization.name]))
  const list = useListView(rows, {
    id: 'insurers.matrix', scope, text: ({ group, unit }) => [unit.name, group.organization.name, group.station.name],
    filters: companies.size > 1 ? { company: { all: '全部公司', of: ({ group }) => group.organization.id, text: id => companies.get(id) ?? id } } : {},
  })
  return (
    <ListFrame list={list} label="塘和地块" unit="个" search="塘名、地块名、公司、基地"
      empty={<EmptyState title="这家保险公司现在看不到任何塘或地块。" description="授权生效或到了开始日期后会出现在这里。" />}>
      <div className="ins-matrix">
        <div className="ins-matrix__scroll" role="region" aria-label="按塘/地块看" tabIndex={0}>
          <table className="ins-matrix__table">
            <thead>
              <tr>
                <th scope="col">塘 / 地块</th>
                {catalog.categories.map(item => <th key={item.code} scope="col" className="is-center">{item.label}</th>)}
                <th scope="col">到期</th>
              </tr>
            </thead>
            <tbody>
              {list.rows.map(({ group, unit }, index) => [
                // 每页第一行、每换一个基地都写一次：同一个基地跨页时也看得出是哪里的塘
                list.rows[index - 1]?.group !== group && (
                  <tr key={`${group.organization.id}-${group.station.station_id}`} className="ins-matrix__group">
                    <th scope="colgroup" colSpan={catalog.categories.length + 2}>{group.organization.name} › {group.station.name}</th>
                  </tr>
                ),
                <tr key={unit.unit_id}>
                  <th scope="row" className="ins-matrix__unit">{unit.name} <span className="ins-chip">{unitTypeLabel(unit.unit_type)}</span></th>
                  {catalog.categories.map(item => {
                    // 摄像头照片只对地块有效：塘上即使授权勾了也看不到，写“不适用”
                    if (item.code === 'CAMERA' && unit.unit_type !== 'FIELD') return <td key={item.code} className="is-center ins-muted"><span aria-hidden="true">—</span><span className="ds-visually-hidden">{item.label}：不适用</span></td>
                    const active = unit.active.includes(item.code), pending = !active && unit.pending.includes(item.code)
                    return (
                      <td key={item.code} className="is-center">
                        {active ? <span className="ins-dot" role="img" aria-label={`${item.label}：现在能看`} title="现在能看" />
                          : pending ? <span className="ins-dot is-pending" role="img" aria-label={`${item.label}：还没开始`} title="授权还没到开始日期" />
                            : <span className="ds-visually-hidden">{item.label}：不能看</span>}
                      </td>
                    )
                  })}
                  <td className="ins-num">{unit.valid_until}</td>
                </tr>,
              ])}
            </tbody>
          </table>
        </div>
        <p className="ins-muted">实心点 = 现在能看；空心圈 = 授权还没到开始日期。</p>
      </div>
    </ListFrame>
  )
}
