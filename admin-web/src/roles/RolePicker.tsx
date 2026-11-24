import { useId, useRef, type KeyboardEvent } from 'react'
import { cx } from '../design'
import { RoleIcon, roleSummary } from './model'
import { ROLE_ORDER, isLockedRole, roleLabel, type PermissionCatalog, type RoleCode, type RoleDefinition } from './roles.api'
import './roles.css'

export interface RolePickerProps {
  /** 当前选中的职责；'' = 还没选（沿用原职责）。 */
  value: string
  onChange: (code: RoleCode) => void
  catalog: PermissionCatalog
  roles: RoleDefinition[]
  label?: string
  /** 只显示这些职责的卡片（场长添加人员时没有“场长”卡）；不传 = 8 张都显示，公司超级管理员卡只显示不可选。 */
  allowed?: readonly RoleCode[]
  disabled?: boolean
  className?: string
}

/**
 * 职责卡片单选：8 张卡片（线性图标 + 名称 + 一句话），公司超级管理员卡片只显示、不能在这里选；
 * 下方两行“能做 / 不能做”跟随所选职责即时变化。键盘 ←/→ 在可选卡片间移动。
 */
export default function RolePicker({ value, onChange, catalog, roles, label = '职责', allowed, disabled = false, className }: RolePickerProps) {
  const id = useId()
  const refs = useRef(new Map<string, HTMLButtonElement>())
  const byCode = new Map(roles.map(role => [role.role_code, role]))
  const cards = ROLE_ORDER.filter(code => !allowed || allowed.includes(code)).map(code => byCode.get(code) ?? { role_code: code, name: roleLabel(code), who: '', device: '', editable: !isLockedRole(code), version: 0, item_keys: [], people_count: 0, company_count: 0 })
  const selectable = (code: RoleCode) => code !== 'COMPANY_ADMIN'
  const selected = cards.find(card => card.role_code === (value === 'PHOTO_MANAGER' ? 'FARMER' : value))
  const summary = selected ? roleSummary(catalog, selected.role_code, selected.item_keys) : null
  const focusCode = selected && selectable(selected.role_code) ? selected.role_code : cards.find(card => selectable(card.role_code))?.role_code
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key) || disabled) return
    if (!focusCode) return
    event.preventDefault()
    const codes: RoleCode[] = cards.map(card => card.role_code).filter(selectable)
    const at = Math.max(0, focusCode ? codes.indexOf(focusCode) : 0)
    const next = codes[(at + (event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 1) + codes.length) % codes.length]
    refs.current.get(next)?.focus()
    onChange(next)
  }
  return (
    <div className={cx('role-picker', className)}>
      <span className="role-picker__label" id={`${id}-label`}>{label}</span>
      <div className="role-picker__cards" role="radiogroup" aria-labelledby={`${id}-label`} aria-describedby={summary ? `${id}-summary` : undefined} onKeyDown={onKeyDown}>
        {cards.map(card => {
          const active = card.role_code === selected?.role_code
          const locked = !selectable(card.role_code)
          return (
            <button key={card.role_code} ref={node => { if (node) refs.current.set(card.role_code, node); else refs.current.delete(card.role_code) }}
              type="button" role="radio" aria-checked={active} aria-label={card.name} title={locked ? `${card.name}：在“公司设置”里添加` : card.who || card.name}
              tabIndex={card.role_code === focusCode ? 0 : -1} disabled={disabled || locked}
              className={cx('role-card', active && 'is-active', locked && 'is-locked')}
              onClick={() => { if (!active) onChange(card.role_code) }}>
              <span className="role-card__icon"><RoleIcon code={card.role_code} /></span>
              <span className="role-card__text">
                <span className="role-card__name">{card.name}</span>
                <span className="role-card__who">{locked ? '在“公司设置”里添加' : card.who}</span>
              </span>
            </button>
          )
        })}
      </div>
      {summary && (
        <div className="role-picker__summary" id={`${id}-summary`} aria-live="polite">
          <p><span className="role-picker__mark role-picker__mark--can" aria-hidden="true">✓</span><span className="role-picker__key">能做</span>{summary.can}</p>
          <p><span className="role-picker__mark role-picker__mark--cannot" aria-hidden="true">✕</span><span className="role-picker__key">不能</span>{summary.cannot}</p>
        </div>
      )}
    </div>
  )
}
