import { EmptyState } from '../design'
import type { Catalog, MatrixGroup } from './insurers.api'
import { unitTypeLabel } from './model'

/** 按塘看：行按“公司 › 基地”分组，列是九类；实心点 = 现在能看，空心圈 = 授权还没到开始日期。表格在自己的框里横向滚动。 */
export default function GrantMatrix({ groups, catalog }: { groups: MatrixGroup[]; catalog: Catalog }) {
  if (!groups.length) return <EmptyState title="这家保险公司现在看不到任何塘。" description="授权生效或到了开始日期后会出现在这里。" />
  return (
    <div className="ins-matrix">
      <div className="ins-matrix__scroll" role="region" aria-label="按塘看" tabIndex={0}>
        <table className="ins-matrix__table">
          <thead>
            <tr>
              <th scope="col">塘 / 地块</th>
              {catalog.categories.map(item => <th key={item.code} scope="col" className="is-center">{item.label}</th>)}
              <th scope="col">到期</th>
            </tr>
          </thead>
          <tbody>
            {groups.map(group => [
              <tr key={`${group.organization.id}-${group.station.station_id}`} className="ins-matrix__group">
                <th scope="colgroup" colSpan={catalog.categories.length + 2}>{group.organization.name} › {group.station.name}</th>
              </tr>,
              ...group.units.map(unit => (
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
                </tr>
              )),
            ])}
          </tbody>
        </table>
      </div>
      <p className="ins-muted">实心点 = 现在能看；空心圈 = 授权还没到开始日期。</p>
    </div>
  )
}
