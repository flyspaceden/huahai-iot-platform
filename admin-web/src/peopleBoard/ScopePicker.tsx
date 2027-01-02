// 范围：全公司 / 整个基地 / 指定的塘（§5.5）。场长只看到本基地、没有“全公司”；职责是场长 / 仓管员 / 只看大屏时没有“指定的塘和地块”。
import { useEffect, useState } from 'react'
import { MANY, PickSearch, matches } from '../devices/PickList'
import { Button, Checkbox, Segmented, compareValues } from '../design'
import type { RoleCode } from '../roles/roles.api'
import type { ScopeInput, ScopeMode, ScopeView } from './people.api'

export interface ScopeDraft { mode: ScopeMode; station_ids: string[]; unit_ids: string[] }
export interface ScopeStation { id: string; name: string }
export interface ScopeUnit { id: string; name: string; station_id: string }

export const EMPTY_SCOPE: ScopeDraft = { mode: 'UNITS', station_ids: [], unit_ids: [] }

/** 这个职责、这个人（场长只能本基地）能选哪几种范围。 */
export function scopeModes(role: RoleCode | '', limited: boolean): ScopeMode[] {
  const modes: ScopeMode[] = limited ? [] : ['ALL_COMPANY']
  modes.push('STATIONS')
  // 场长、仓管员按基地；只看大屏按基地显示，也不能分塘
  if (role !== 'MANAGER' && role !== 'WAREHOUSE' && role !== 'SCREEN_VIEWER') modes.push('UNITS')
  return modes
}

/** 已有范围 → 可编辑的草稿（旧的组 / 仓库组合按“指定的塘和地块”重新选）。 */
export function draftFromView(view?: ScopeView, scopeMode?: string): ScopeDraft {
  if (view?.mode === 'ALL_COMPANY' || (!view && scopeMode === 'ALL_COMPANY')) return { mode: 'ALL_COMPANY', station_ids: [], unit_ids: [] }
  if (view?.mode === 'STATIONS') return { mode: 'STATIONS', station_ids: [...view.station_ids], unit_ids: [] }
  return { mode: 'UNITS', station_ids: [], unit_ids: view?.mode === 'UNITS' ? [...view.unit_ids] : [] }
}

/** 填写不完整时的提示；完整返回 ''。 */
export function scopeProblem(draft: ScopeDraft): string {
  if (draft.mode === 'STATIONS' && !draft.station_ids.length) return '请至少选一个基地'
  if (draft.mode === 'UNITS' && !draft.unit_ids.length) return '请至少选一个塘或地块'
  return ''
}

export function toScopeInput(draft: ScopeDraft): ScopeInput {
  if (draft.mode === 'STATIONS') return { mode: 'STATIONS', station_ids: draft.station_ids }
  if (draft.mode === 'UNITS') return { mode: 'UNITS', unit_ids: draft.unit_ids }
  return { mode: 'ALL_COMPANY' }
}

const MODE_LABELS: Record<ScopeMode, string> = { ALL_COMPANY: '全公司', STATIONS: '整个基地', UNITS: '指定的塘和地块' }

export interface ScopePickerProps {
  value: ScopeDraft
  onChange: (next: ScopeDraft) => void
  role: RoleCode | ''
  /** 可选的基地（场长时只传本基地）。 */
  stations: ScopeStation[]
  units: ScopeUnit[]
  /** 场长：只能本基地，没有“全公司”。 */
  limited?: boolean
  error?: string
  disabled?: boolean
}

export default function ScopePicker({ value, onChange, role, stations, units, limited = false, error, disabled = false }: ScopePickerProps) {
  const modes = scopeModes(role, limited)
  const stationIds = new Set(stations.map(station => station.id))
  // 换了职责后当前方式不再可选（例如改成场长时的“指定的塘和地块”）：换到最近的一种
  useEffect(() => {
    if (!modes.includes(value.mode)) onChange({ ...value, mode: modes.includes('STATIONS') ? 'STATIONS' : modes[0] })
  }, [modes.join(), value.mode])

  const pick = (field: 'station_ids' | 'unit_ids') => (ids: string[], on: boolean) => {
    const rest = value[field].filter(id => !ids.includes(id))
    onChange({ ...value, [field]: on ? [...value[field], ...ids.filter(id => !value[field].includes(id))] : rest })
  }
  const groups: PickGroup[] = stations.map(station => ({ ...station, items: units.filter(unit => unit.station_id === station.id) }))
  if (!limited) groups.push({ id: '', name: '其他塘和地块', items: units.filter(unit => !stationIds.has(unit.station_id)) })
  const ponds = groups.filter(group => group.items.length).map(group => ({ ...group, items: [...group.items].sort((a, b) => compareValues(a.name, b.name, 'asc')) }))

  return (
    <fieldset className="people-scope" disabled={disabled}>
      <legend className="role-picker__label">范围</legend>
      <Segmented label="范围" value={value.mode} onChange={next => onChange({ ...value, mode: next as ScopeMode })}
        options={modes.map(mode => ({ value: mode, label: MODE_LABELS[mode] }))} />
      {value.mode === 'STATIONS' && (stations.length
        ? <PickMany key="stations" what="基地" unit="个" groups={[{ id: 'stations', name: '', items: stations }]} picked={value.station_ids} pick={pick('station_ids')} />
        : <p className="people-muted">还没有可选的基地</p>)}
      {value.mode === 'UNITS' && (ponds.length
        ? <PickMany key="units" what="塘和地块" unit="个" groups={ponds} picked={value.unit_ids} pick={pick('unit_ids')} />
        : <p className="people-muted">还没有可选的塘或地块</p>)}
      {error && <p className="board-error" role="alert">{error}</p>}
    </fieldset>
  )
}

interface PickGroup { id: string; name: string; items: Array<{ id: string; name: string }> }

/**
 * 勾基地、勾塘。十来个以内全部摊开；再多就按基地折叠，能搜、能只看已选的。
 * 这里是给人开权限：“全选”只选眼前列出来的，按钮上写明选的是哪些、多少个；折叠起来看不见的不会被选上。
 */
function PickMany({ what, unit, groups, picked, pick }: { what: string; unit: string; groups: PickGroup[]; picked: string[]; pick: (ids: string[], on: boolean) => void }) {
  const [query, setQuery] = useState('')
  const [open, setOpen] = useState<string[]>([])
  // 点“只看已选”那一刻选着的：在里面取消了也留着，点错了能马上勾回来
  const [kept, setKept] = useState<string[] | null>(null)
  const all = groups.flatMap(group => group.items), chosen = new Set(picked)
  const many = all.length > MANY, searching = many && query.trim() !== '', onlyPicked = many && kept !== null
  const count = all.filter(item => chosen.has(item.id)).length, unlisted = picked.length - count
  const shown = groups.map(group => ({ ...group, total: group.items.length, chosen: group.items.filter(item => chosen.has(item.id)).length,
    items: group.items.filter(item => onlyPicked ? chosen.has(item.id) || kept!.includes(item.id) : !searching || matches(query, [group.name, item.name])) })).filter(group => group.items.length)
  const found = shown.flatMap(group => group.items)
  const pickAll = (items: PickGroup['items'], which: string) => {
    const on = items.some(item => !chosen.has(item.id))
    return <Button size="sm" className="people-scope__all" onClick={() => pick(items.map(item => item.id), on)}>{`${on ? '全选' : '取消'}${which} ${items.length} ${unit}${what}`}</Button>
  }
  return (
    <div className="people-scope__pick">
      {many && <div className="people-scope__tools">
        <PickSearch label={what} value={query} onChange={next => { setQuery(next); setKept(null) }} />
        <Button size="sm" aria-pressed={onlyPicked} variant={onlyPicked ? 'primary' : 'secondary'} disabled={!count && !onlyPicked}
          onClick={() => { setKept(onlyPicked ? null : picked); setQuery('') }}>{`只看已选（${count}）`}</Button>
        {searching && found.length > 1 && pickAll(found, '搜到的')}
      </div>}
      {unlisted > 0 && <p className="people-muted">{`另外还选着 ${unlisted} ${unit}${what}，已停用或你看不到，这里没有列出。`}</p>}
      {!found.length && <p className="people-muted" role="status">没有找到</p>}
      {found.length > 0 && <div className="people-scope__ponds">
        {shown.map(group => {
          const fold = many && groups.length > 1 && !searching && !onlyPicked, unfolded = !fold || open.includes(group.id)
          const tally = <span className="people-scope__tally">{group.chosen ? `已选 ${group.chosen} / ${group.total}` : `${group.total} ${unit}`}</span>
          return (
            <div key={group.id} className="people-scope__station" role="group" aria-label={group.name || what}>
              {group.name && (fold
                ? <button type="button" className="people-scope__head" aria-expanded={unfolded} onClick={() => setOpen(now => now.includes(group.id) ? now.filter(id => id !== group.id) : [...now, group.id])}><span>{group.name}</span>{tally}</button>
                : <p className="people-scope__head"><span>{group.name}</span>{tally}</p>)}
              {unfolded && <>
                {many && !searching && !onlyPicked && group.items.length > 1 && pickAll(group.items, group.id && group.name ? `${group.name}的` : '这')}
                <div className="people-scope__choices">
                  {group.items.map(item => <Checkbox key={item.id} label={item.name} checked={chosen.has(item.id)} onChange={() => pick([item.id], !chosen.has(item.id))} />)}
                </div>
              </>}
            </div>
          )
        })}
      </div>}
    </div>
  )
}
