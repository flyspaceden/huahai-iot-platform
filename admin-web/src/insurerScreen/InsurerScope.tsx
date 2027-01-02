// 中栏“承保范围示意”：只画可见单元；有轮廓画轮廓、没有画方块；预警中的塘用警示色、设备离线的用灰色；点一口塘选中它。
import { useMemo } from 'react'
import type { GeometryItem, HomeUnit } from './insurerScreen.api'
import { project } from './model'

const SIZE: [number, number] = [800, 480]
const tone = (unit: HomeUnit) => unit.status === 'ALERTING' ? 'is-alerting' : unit.status === 'OFFLINE' ? 'is-offline' : 'is-ok'
export const statusText = (unit: HomeUnit) => unit.status === 'ALERTING' ? '预警中' : unit.status === 'OFFLINE' ? '设备离线' : '已授权'

export default function InsurerScope({ units, geometries, selected, insurerName, onSelect }: {
  units: HomeUnit[]; geometries: GeometryItem[] | null; selected: string; insurerName: string; onSelect: (unitId: string) => void
}) {
  // 只画首页里可见的单元；地理范围读不到时一律排成方块
  const shapes = useMemo(() => {
    const byId = new Map((geometries ?? []).map(item => [item.unit_id, item.geometry]))
    return project(units.map(unit => ({ unit_id: unit.unit_id, geometry: byId.get(unit.unit_id) ?? null })), SIZE)
  }, [units, geometries])
  const byUnit = new Map(units.map(unit => [unit.unit_id, unit]))
  return <>
    <svg className="isc-scope" viewBox={`0 0 ${SIZE[0]} ${SIZE[1]}`} role="group" aria-label="被授权的塘和地块分布示意">
      <rect className="isc-scope__frame" x="1" y="1" width={SIZE[0] - 2} height={SIZE[1] - 2} rx="8" />
      {shapes.map(shape => {
        const unit = byUnit.get(shape.unitId)!
        const on = unit.unit_id === selected
        const reading = unit.readings?.[0]
        const cx = shape.box.x + shape.box.w / 2, cy = shape.box.y + shape.box.h / 2
        return <g key={unit.unit_id} className={`isc-scope__unit ${tone(unit)}${on ? ' is-selected' : ''}`} role="button" tabIndex={0}
          aria-pressed={on} aria-label={`${unit.name}，${statusText(unit)}`}
          onClick={() => onSelect(unit.unit_id)}
          onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(unit.unit_id) } }}>
          {shape.path
            ? <path d={shape.path} />
            : <rect x={shape.box.x} y={shape.box.y} width={shape.box.w} height={shape.box.h} rx={unit.unit_type === 'POND' ? 14 : 4} />}
          <text x={cx} y={reading ? cy - 4 : cy + 5} textAnchor="middle" className="isc-scope__name">{unit.name}</text>
          {reading && <text x={cx} y={cy + 16} textAnchor="middle" className="isc-scope__value">{reading.metric_name} {reading.value_text}{reading.unit ? ` ${reading.unit}` : ''}</text>}
        </g>
      })}
    </svg>
    <p className="isc-muted">只画出授权给 {insurerName} 的塘和地块，这个基地的其他塘和地块不出现。</p>
  </>
}
