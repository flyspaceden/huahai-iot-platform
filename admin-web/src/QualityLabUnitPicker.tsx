// 资料所属的塘口和地块：可能上千个，按基地分组、框内滚动；搜索只影响看到哪些，选好的一直都在。
import { useState } from 'react'
import { Button, ListFrame, compareValues, useListView } from './design'
import { abbreviateIdentifier } from './identifierText'
import { UNIT_TYPE_WORDS, unitOptionLabel } from './labDocumentCategory'
import type { QualityUnit } from './qualityReportTypes'

interface Choice { id: string; base: string; name: string; full: string; type?: string }
const FEW = 5

export default function QualityLabUnitPicker({ units, value, readOnly, onChange }: { units: QualityUnit[]; value: string[]; readOnly?: boolean; onChange: (next: string[]) => void }) {
  const [only, setOnly] = useState(false)
  const picked = new Set(value), known = new Set(units.map(item => item.unit_id))
  const choices: Choice[] = [
    ...units.filter(item => picked.has(item.unit_id) || !readOnly && item.can_edit_lab).map(item => ({ id: item.unit_id, base: item.base_name, name: (item.unit_type && UNIT_TYPE_WORDS[item.unit_type] ? UNIT_TYPE_WORDS[item.unit_type] + ' · ' : '') + item.name, full: unitOptionLabel(item), type: item.unit_type })),
    ...value.filter(id => !known.has(id)).map(id => ({ id, base: '不在当前目录', name: '塘口或地块标识 ' + abbreviateIdentifier(id), full: '塘口或地块标识 ' + abbreviateIdentifier(id) })),
  ].sort((a, b) => compareValues(a.base, b.base, 'asc') || compareValues(a.name, b.name, 'asc'))
  const onlyPicked = only && value.length > 0, many = choices.length > FEW
  const list = useListView(onlyPicked ? choices.filter(item => picked.has(item.id)) : choices, {
    id: 'quality.lab.units', initial: {}, text: item => [item.full],
    filters: {
      // 只有一个基地、一种类型时没什么可筛
      ...(new Set(choices.map(item => item.base)).size > 1 ? { base: { all: '全部基地', of: (item: Choice) => item.base } } : {}),
      ...(new Set(choices.map(item => item.type)).size > 1 ? { type: { all: '塘口和地块', label: '单元类型', of: (item: Choice) => item.type && UNIT_TYPE_WORDS[item.type] } } : {}),
    },
  })
  const shown = list.matched, allShown = shown.length > 0 && shown.every(item => picked.has(item.id))
  const groups = [...new Set(shown.map(item => item.base))].map(base => ({ base, items: shown.filter(item => item.base === base) }))
  const toggleShown = () => { const ids = new Set(shown.map(item => item.id)); onChange(allShown ? value.filter(id => !ids.has(id)) : [...new Set([...value, ...ids])]) }
  const box = <div className="quality-lab-units__box">{groups.map(group => <div key={group.base} role="group" aria-label={group.base}><p>{group.base}</p><div>{group.items.map(item => <label key={item.id}><input type="checkbox" aria-label={item.full} checked={picked.has(item.id)} onChange={event => onChange(event.target.checked ? [...value, item.id] : value.filter(id => id !== item.id))} />{item.name}</label>)}</div></div>)}</div>
  // 只看：外层整块停用，搜索和筛选点不了，直接按基地列出来
  if (readOnly) return <fieldset className="quality-lab-units" aria-label="所属塘口或地块">{box}</fieldset>
  return <fieldset className="quality-lab-units" aria-label="所属塘口或地块">
    <ListFrame list={{ ...list, total: shown.length, hasMore: false, sizes: [Math.max(shown.length, 1)], size: Math.max(shown.length, 1), page: 1 }} label="塘口和地块" unit="个" search="塘名、地块名、基地" always={many}
      end={many ? <><Button size="sm" aria-pressed={onlyPicked} disabled={!value.length} onClick={() => setOnly(!onlyPicked)}>{onlyPicked ? '看全部' : '只看已选'}（{value.length}）</Button><Button size="sm" disabled={!shown.length} onClick={toggleShown}>{allShown ? '取消' : '全选'}{list.active ? '符合条件的' : ''}（{shown.length}）</Button></> : undefined}
      empty={<p className="quality-note">当前没有可以选的塘口和地块</p>}>
      {box}
    </ListFrame>
  </fieldset>
}
