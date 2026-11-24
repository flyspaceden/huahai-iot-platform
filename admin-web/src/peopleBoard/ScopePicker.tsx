// 范围：全公司 / 整个基地 / 指定的塘（§5.5）。场长只看到本基地、没有“全公司”；职责是场长 / 仓管员 / 只看大屏时没有“指定的塘”。
import { useEffect } from 'react'
import { Checkbox, Segmented } from '../design'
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

/** 已有范围 → 可编辑的草稿（旧的组 / 仓库组合按“指定的塘”重新选）。 */
export function draftFromView(view?: ScopeView, scopeMode?: string): ScopeDraft {
  if (view?.mode === 'ALL_COMPANY' || (!view && scopeMode === 'ALL_COMPANY')) return { mode: 'ALL_COMPANY', station_ids: [], unit_ids: [] }
  if (view?.mode === 'STATIONS') return { mode: 'STATIONS', station_ids: [...view.station_ids], unit_ids: [] }
  return { mode: 'UNITS', station_ids: [], unit_ids: view?.mode === 'UNITS' ? [...view.unit_ids] : [] }
}

/** 填写不完整时的提示；完整返回 ''。 */
export function scopeProblem(draft: ScopeDraft): string {
  if (draft.mode === 'STATIONS' && !draft.station_ids.length) return '请至少选一个基地'
  if (draft.mode === 'UNITS' && !draft.unit_ids.length) return '请至少选一口塘'
  return ''
}

export function toScopeInput(draft: ScopeDraft): ScopeInput {
  if (draft.mode === 'STATIONS') return { mode: 'STATIONS', station_ids: draft.station_ids }
  if (draft.mode === 'UNITS') return { mode: 'UNITS', unit_ids: draft.unit_ids }
  return { mode: 'ALL_COMPANY' }
}

const MODE_LABELS: Record<ScopeMode, string> = { ALL_COMPANY: '全公司', STATIONS: '整个基地', UNITS: '指定的塘' }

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
  // 换了职责后当前方式不再可选（例如改成场长时的“指定的塘”）：换到最近的一种
  useEffect(() => {
    if (!modes.includes(value.mode)) onChange({ ...value, mode: modes.includes('STATIONS') ? 'STATIONS' : modes[0] })
  }, [modes.join(), value.mode])

  const toggle = (field: 'station_ids' | 'unit_ids', id: string) => {
    const list = value[field]
    onChange({ ...value, [field]: list.includes(id) ? list.filter(item => item !== id) : [...list, id] })
  }
  const groups = stations.map(station => ({ station, ponds: units.filter(unit => unit.station_id === station.id) })).filter(group => group.ponds.length)
  const loose = limited ? [] : units.filter(unit => !stationIds.has(unit.station_id))

  return (
    <fieldset className="people-scope" disabled={disabled}>
      <legend className="role-picker__label">范围</legend>
      <Segmented label="范围" value={value.mode} onChange={next => onChange({ ...value, mode: next as ScopeMode })}
        options={modes.map(mode => ({ value: mode, label: MODE_LABELS[mode] }))} />
      {value.mode === 'STATIONS' && (
        stations.length ? <div className="people-scope__choices" role="group" aria-label="基地">
          {stations.map(station => <Checkbox key={station.id} label={station.name} checked={value.station_ids.includes(station.id)} onChange={() => toggle('station_ids', station.id)} />)}
        </div> : <p className="people-muted">还没有可选的基地</p>
      )}
      {value.mode === 'UNITS' && (
        groups.length || loose.length ? <div className="people-scope__ponds">
          {groups.map(({ station, ponds }) => (
            <div key={station.id} className="people-scope__station" role="group" aria-label={station.name}>
              <p className="people-scope__station-name">{station.name}</p>
              <div className="people-scope__choices">
                {ponds.map(pond => <Checkbox key={pond.id} label={pond.name} checked={value.unit_ids.includes(pond.id)} onChange={() => toggle('unit_ids', pond.id)} />)}
              </div>
            </div>
          ))}
          {loose.length > 0 && <div className="people-scope__station" role="group" aria-label="其他塘">
            <div className="people-scope__choices">
              {loose.map(pond => <Checkbox key={pond.id} label={pond.name} checked={value.unit_ids.includes(pond.id)} onChange={() => toggle('unit_ids', pond.id)} />)}
            </div>
          </div>}
        </div> : <p className="people-muted">还没有可选的塘</p>
      )}
      {error && <p className="board-error" role="alert">{error}</p>}
    </fieldset>
  )
}
