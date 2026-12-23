import { useState } from 'react'
import { Button, Checkbox, Segmented } from '../design'
import { MANY, PickSearch, matches } from '../devices/PickList'
import type { GrantBody, ScopeMode } from './insurers.api'
import { unitTypeLabel, type ScopeOptions } from './model'

export interface GrantScopePickerProps {
  /** 在用的基地和塘；修改时含原授权里已停用的（stopped）。 */
  options: ScopeOptions
  scope: GrantBody['scope']
  onChange: (scope: GrantBody['scope']) => void
}

/** 授权范围：整个基地（以后新建的塘自动包含）/ 指定的塘和地块（按基地分组勾选）。 */
export default function GrantScopePicker({ options, scope, onChange }: GrantScopePickerProps) {
  const setMode = (mode: string) => onChange({ ...scope, mode: mode as ScopeMode })
  // 只动点到的这几个；保持可选项里的顺序，提交顺序稳定
  const change = (now: string[], all: string[], ids: string[], on: boolean) => all.filter(id => ids.includes(id) ? on : now.includes(id))
  const stationIds = options.stations.map(station => station.station_id)
  const units = options.stations.flatMap(station => station.units), unitIds = units.map(unit => unit.unit_id)
  const stationMode = scope.mode === 'STATIONS'
  const groups: PickGroup[] = stationMode
    ? [{ id: 'stations', name: '', items: options.stations.map(station => ({ id: station.station_id, label: station.name, texts: [station.name],
      hint: station.stopped ? '停用期间看不到，重新启用后自动恢复；取消勾选就从授权里去掉' : `${station.units.length} 个塘和地块，以后新建的自动包含` })) }]
    : options.stations.map(station => ({ id: station.station_id, name: station.name, items: station.units.map(unit => ({
      id: unit.unit_id, label: unit.unit_type === 'POND' ? unit.name : `${unit.name}（${unitTypeLabel(unit.unit_type)}）`, texts: [station.name, unit.name, unit.code] })) }))
  const onlyPonds = units.every(unit => unit.unit_type === 'POND')
  return (
    <div className="ins-scope">
      <Segmented label="选法" value={scope.mode} onChange={setMode}
        options={[{ value: 'STATIONS', label: '整个基地' }, { value: 'UNITS', label: '指定的塘和地块' }]} />
      {!options.stations.length
        ? <p className="ins-muted">这家公司还没有在用的基地。</p>
        : stationMode
          ? <PickMany key="stations" what="基地" count={n => `${n} 个基地`} groups={groups} picked={scope.station_ids} pick={(ids, on) => onChange({ ...scope, station_ids: change(scope.station_ids, stationIds, ids, on) })} />
          : <PickMany key="units" what="塘和地块" count={n => onlyPonds ? `${n} 口塘` : `${n} 个塘和地块`} groups={groups} picked={scope.unit_ids} pick={(ids, on) => onChange({ ...scope, unit_ids: change(scope.unit_ids, unitIds, ids, on) })} />}
    </div>
  )
}

interface PickItem { id: string; label: string; hint?: string; texts: string[] }
interface PickGroup { id: string; name: string; items: PickItem[] }

/**
 * 十来个以内全部摊开；再多就按基地折叠，能搜、能只看已选的，做法同“人员”里的选范围。
 * 这里是给外面的公司开查看：“全选”只选眼前列出来的，按钮上写明是哪些、多少个；折叠起来的不会被选上。
 */
function PickMany({ what, count, groups, picked, pick }: { what: string; count: (n: number) => string; groups: PickGroup[]; picked: string[]; pick: (ids: string[], on: boolean) => void }) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<string[]>([])
  // 点“只看已选”那一刻选着的：在里面取消了也留着，点错了能马上勾回来
  const [kept, setKept] = useState<string[] | null>(null)
  const all = groups.flatMap(group => group.items), chosen = new Set(picked)
  const many = all.length > MANY, searching = many && query.trim() !== '', onlyPicked = many && kept !== null
  const narrowed = searching || onlyPicked
  const shown = groups.map(group => ({ ...group, total: group.items.length, chosen: group.items.filter(item => chosen.has(item.id)).length,
    items: group.items.filter(item => onlyPicked ? chosen.has(item.id) || kept!.includes(item.id) : !searching || matches(query, item.texts)) })).filter(group => group.items.length || !narrowed)
  const found = shown.flatMap(group => group.items)
  const pickAll = (items: PickItem[], which: string) => {
    const on = items.some(item => !chosen.has(item.id))
    return <Button size="sm" className="ins-pick__all" onClick={() => pick(items.map(item => item.id), on)}>{`${on ? '全选' : '取消'}${which} ${count(items.length)}`}</Button>
  }
  return (
    <div className="ins-pick">
      {many && <div className="ins-pick__tools">
        <PickSearch label={what} value={query} onChange={next => { setQuery(next); setKept(null) }} />
        <Button size="sm" aria-pressed={onlyPicked} variant={onlyPicked ? 'primary' : 'secondary'} disabled={!picked.length && !onlyPicked}
          onClick={() => { setKept(onlyPicked ? null : picked); setQuery('') }}>{`只看已选（${picked.length}）`}</Button>
        {searching && found.length > 1 && pickAll(found, '搜到的')}
      </div>}
      {narrowed && !found.length && <p className="ins-muted" role="status">没有找到</p>}
      {shown.length > 0 && <div className={many ? 'ins-tree ins-tree--scroll' : 'ins-tree'}>
        {shown.map(group => {
          const fold = many && groups.length > 1 && !narrowed, unfolded = !fold || open.includes(group.id)
          const tally = <span className="ins-pick__tally">{group.chosen ? `已选 ${group.chosen} / ${group.total}` : count(group.total)}</span>
          return (
            <div key={group.id} className="ins-tree__station" role="group" aria-label={group.name || what}>
              {group.name && (fold
                ? <button type="button" className="ins-tree__head" aria-expanded={unfolded} onClick={() => setOpen(now => now.includes(group.id) ? now.filter(id => id !== group.id) : [...now, group.id])}><span>{group.name}</span>{tally}</button>
                : <p className="ins-tree__head"><span>{group.name}</span>{tally}</p>)}
              {unfolded && <>
                {many && !narrowed && group.items.length > 1 && pickAll(group.items, group.name ? `${group.name}的` : '这')}
                {group.items.length
                  ? <div className={group.name ? 'ins-tree__units' : 'ins-tree__units ins-tree__units--wide'}>
                    {group.items.map(item => <Checkbox key={item.id} label={item.label} hint={item.hint} checked={chosen.has(item.id)} onChange={event => pick([item.id], event.target.checked)} />)}
                  </div>
                  : <p className="ins-muted">这个基地还没有塘和地块。</p>}
              </>}
            </div>
          )
        })}
      </div>}
    </div>
  )
}
