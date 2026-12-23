// 大屏点开氮磷钾卡片看历次化验值（2026-12-24 用户要求能点开）：上面三格选看哪一项，中间走势，下面每次化验一行。
// 数据就在地块快照里（nutrients.trend，日期早的在前）；一次化验一个点，图的样子和读数走势一致。
import { useState } from 'react'
import { BaseValue, dataName } from './ScreenFieldView'
import { NUTRIENT_CODES, type NutrientCode, type ScreenFieldSnapshot } from './screenFieldData'

const UNIT = 'mg/kg'
const LEFT = 62, RIGHT = 592, TOP = 28, BOTTOM = 188
const short = (value: number) => String(Number(value.toFixed(1)))

export default function NutrientTrendPanel({ field, message, focus, onFocus }: { field: ScreenFieldSnapshot | null; message: string; focus?: string; onFocus: (focus: string) => void }) {
  const [hovered, setHovered] = useState<number | null>(null)
  if (!field) return <p className="command-empty" role="status">{message || '正在读取本地块数据…'}</p>
  const code: NutrientCode = NUTRIENT_CODES.find(item => 'nutrient:' + item === focus) ?? 'N'
  const samples = field.nutrients.trend ?? []
  const points = samples.flatMap(sample => {
    const cell = sample[code], v = cell ? Number(cell.value_text) : NaN
    return cell && Number.isFinite(v) ? [{ day: sample.sampled_on, t: Date.parse(sample.sampled_on), v, text: cell.value_text, grade: cell.grade_short }] : []
  })
  const values = points.map(point => point.v), low = Math.min(...values), high = Math.max(...values)
  const padding = Math.max((high - low) * .1, high * .05, .5)
  const axisMin = Math.max(0, low - padding), axisMax = high + padding
  const first = points[0]?.t ?? 0, last = points.at(-1)?.t ?? 0
  const x = (t: number) => last > first ? LEFT + (t - first) / (last - first) * (RIGHT - LEFT) : (LEFT + RIGHT) / 2
  const y = (v: number) => BOTTOM - (v - axisMin) / (axisMax - axisMin) * (BOTTOM - TOP)
  const current = hovered === null ? null : points[hovered] ?? null
  return <div className="sf-trend">
    <div className="sf-trend-tiles" role="group" aria-label="选择养分">{NUTRIENT_CODES.map(item => {
      const value = field.nutrients.items.find(entry => entry.code === item)?.value_text
      return <button key={item} type="button" className={'sf-tile sf-tile--open' + (value ? '' : ' is-empty')} aria-pressed={item === code} onClick={() => { setHovered(null); onFocus('nutrient:' + item) }}>
        <small>{dataName(item)}</small>
        <span className="sf-value"><b>{value || '未化验'}</b>{value && <small>{UNIT}</small>}</span>
      </button>
    })}</div>
    {points.length === 0 ? <div className="trend-empty">{dataName(code)}还没有带采样日期的化验值</div>
      : <div className="trend-chart-wrap" onMouseLeave={() => setHovered(null)}>
        <svg className="trend-chart" viewBox="0 0 620 240" role="img" aria-label={dataName(code) + '历次化验走势'}>
          {[axisMax, (axisMax + axisMin) / 2, axisMin].map((tick, index) => <g key={index}><line className="trend-chart-grid" x1={LEFT} x2={RIGHT} y1={TOP + index * 80} y2={TOP + index * 80} /><text x="4" y={TOP + 4 + index * 80} fill="currentColor" fontSize="11">{short(tick)}</text></g>)}
          <path d={`M${LEFT} ${TOP} V${BOTTOM} H${RIGHT}`} stroke="currentColor" fill="none" opacity=".35" />
          {points.length > 1 && <polyline className="trend-chart-line" points={points.map(point => `${x(point.t)},${y(point.v)}`).join(' ')} />}
          {current && <><line className="trend-crosshair" x1={x(current.t)} x2={x(current.t)} y1={TOP} y2={BOTTOM} /><line className="trend-crosshair" x1={LEFT} x2={x(current.t)} y1={y(current.v)} y2={y(current.v)} /></>}
          {points.map((point, index) => <circle key={point.day} className="trend-point" cx={x(point.t)} cy={y(point.v)} r={hovered === index ? 7 : 4.5} tabIndex={0} aria-label={`${point.day}，${point.text} ${UNIT}，${point.grade}`}
            onMouseEnter={() => setHovered(index)} onFocus={() => setHovered(index)} onBlur={() => setHovered(null)} />)}
          {current && (() => { const at = Math.min(Math.max(x(current.t), 106), 548); return <g className="trend-axis-marks" aria-hidden="true"><rect x="2" y={y(current.v) - 9} width="58" height="18" rx="3" /><text x="31" y={y(current.v) + 4} textAnchor="middle">{current.text}</text><rect x={at - 44} y="193" width="88" height="18" rx="3" /><text x={at} y="206" textAnchor="middle">{current.day}</text></g> })()}
          {points.length > 1 ? <><text x={LEFT} y="222" fill="currentColor" fontSize="11">{points[0].day}</text><text x={RIGHT} y="222" textAnchor="end" fill="currentColor" fontSize="11">{points.at(-1)!.day}</text></>
            : <text x={(LEFT + RIGHT) / 2} y="222" textAnchor="middle" fill="currentColor" fontSize="11">{points[0].day}</text>}
        </svg>
        {current && <div className="trend-tooltip" style={x(current.t) > 365 ? { left: 12 } : { right: 12 }}><strong>{current.day}</strong><strong>{current.text} {UNIT}</strong><span>{current.grade}</span></div>}
      </div>}
    {points.length === 1 && <p className="trend-note">只有 1 次化验，再有一次就能连成线。</p>}
    {samples.length > 0 && <div className="sf-table-wrap"><table className="sf-table" aria-label="历次化验值">
      <thead><tr><th scope="col">采样日期</th>{NUTRIENT_CODES.map(item => <th key={item} scope="col">{dataName(item)}</th>)}</tr></thead>
      <tbody>{[...samples].reverse().map(sample => <tr key={sample.sampled_on}><th scope="row">{sample.sampled_on}</th>{NUTRIENT_CODES.map(item => <td key={item}><BaseValue value={sample[item]} /></td>)}</tr>)}</tbody>
    </table></div>}
  </div>
}
