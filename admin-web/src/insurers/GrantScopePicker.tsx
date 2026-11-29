import { Checkbox, Segmented } from '../design'
import type { GrantBody, ScopeMode } from './insurers.api'
import { unitTypeLabel, type ScopeOptions } from './model'

export interface GrantScopePickerProps {
  /** 在用的基地和塘；修改时含原授权里已停用的（stopped）。 */
  options: ScopeOptions
  scope: GrantBody['scope']
  onChange: (scope: GrantBody['scope']) => void
}

const toggle = (list: string[], id: string, on: boolean) => (on ? (list.includes(id) ? list : [...list, id]) : list.filter(item => item !== id))

/** 授权范围：整个基地（以后新建的塘自动包含）/ 指定的塘和地块（按基地分组勾选）。 */
export default function GrantScopePicker({ options, scope, onChange }: GrantScopePickerProps) {
  const setMode = (mode: string) => onChange({ ...scope, mode: mode as ScopeMode })
  // 保持可选项里的顺序，提交顺序稳定
  const ordered = (ids: string[], all: string[]) => all.filter(id => ids.includes(id))
  const stationIds = options.stations.map(station => station.station_id)
  const unitIds = options.stations.flatMap(station => station.units.map(unit => unit.unit_id))
  return (
    <div className="ins-scope">
      <Segmented label="选法" value={scope.mode} onChange={setMode}
        options={[{ value: 'STATIONS', label: '整个基地' }, { value: 'UNITS', label: '指定的塘和地块' }]} />
      {!options.stations.length
        ? <p className="ins-muted">这家公司还没有在用的基地。</p>
        : (
          <div className="ins-tree">
            {scope.mode === 'STATIONS'
              ? options.stations.map(station => (
                <Checkbox key={station.station_id} label={station.name} hint={station.stopped ? '停用期间看不到，重新启用后自动恢复；取消勾选就从授权里去掉' : `${station.units.length} 个塘和地块，以后新建的自动包含`}
                  checked={scope.station_ids.includes(station.station_id)}
                  onChange={event => onChange({ ...scope, station_ids: ordered(toggle(scope.station_ids, station.station_id, event.target.checked), stationIds) })} />
              ))
              : options.stations.map(station => (
                <fieldset key={station.station_id} className="ins-tree__station">
                  <legend className="ins-tree__name">{station.name}</legend>
                  {station.units.length
                    ? <div className="ins-tree__units">
                      {station.units.map(unit => (
                        <Checkbox key={unit.unit_id} label={unit.unit_type === 'POND' ? unit.name : `${unit.name}（${unitTypeLabel(unit.unit_type)}）`}
                          checked={scope.unit_ids.includes(unit.unit_id)}
                          onChange={event => onChange({ ...scope, unit_ids: ordered(toggle(scope.unit_ids, unit.unit_id, event.target.checked), unitIds) })} />
                      ))}
                    </div>
                    : <p className="ins-muted">这个基地还没有塘和地块。</p>}
                </fieldset>
              ))}
          </div>
        )}
    </div>
  )
}
