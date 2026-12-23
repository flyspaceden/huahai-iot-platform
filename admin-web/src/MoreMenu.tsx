import { useEffect, useId, useLayoutEffect, useRef, useState, type KeyboardEvent } from 'react'
import { IconButton } from './design'
import './MoreMenu.css'

/** 更多菜单：打开后焦点进菜单，上下键移动，Esc 关掉并把焦点还给按钮。label 是读屏名字，一页有几个时要分得清是谁的。 */
export interface MenuItem { label: string; danger?: boolean; disabled?: boolean; onSelect: () => void }

export default function MoreMenu({ items, label = '更多' }: { label?: string; items: MenuItem[] }) {
  const [open, setOpen] = useState(false), [up, setUp] = useState(false)
  const id = useId(), root = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null), menu = useRef<HTMLDivElement>(null)
  const options = () => [...root.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? []]
  // 列表靠下的几行，下面放不下就往上弹
  useLayoutEffect(() => {
    if (!open || !menu.current || !trigger.current) return
    const { top, bottom } = trigger.current.getBoundingClientRect(), height = menu.current.offsetHeight + 8
    setUp(bottom + height > window.innerHeight && top > height)
  }, [open])
  useEffect(() => {
    if (!open) return
    options()[0]?.focus({ preventScroll: true })
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    return () => document.removeEventListener('pointerdown', outside)
  }, [open])
  const onKeyDown = (event: KeyboardEvent) => {
    if (!open) return
    if (event.key === 'Tab') return setOpen(false)
    if (event.key === 'Escape') { event.preventDefault(); setOpen(false); trigger.current?.focus(); return }
    const all = options(), at = all.indexOf(document.activeElement as HTMLButtonElement)
    const next = { ArrowDown: at + 1, ArrowUp: at - 1, Home: 0, End: all.length - 1 }[event.key]
    if (next === undefined) return
    event.preventDefault()
    all[(next + all.length) % all.length]?.focus()
  }
  return <div className="more-menu" ref={root} onKeyDown={onKeyDown}>
    <IconButton ref={trigger} variant="secondary" label={label} aria-haspopup="menu" aria-expanded={open} aria-controls={open ? id : undefined} onClick={() => setOpen(value => !value)}
      icon={<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="1.8" /><circle cx="12" cy="12" r="1.8" /><circle cx="19" cy="12" r="1.8" /></svg>} />
    {open && <div role="menu" id={id} aria-label={label} ref={menu} className={up ? 'is-up' : undefined}>{items.map(item => <button type="button" role="menuitem" tabIndex={-1} key={item.label} disabled={item.disabled} className={item.danger ? 'is-danger' : undefined}
      onClick={() => { setOpen(false); trigger.current?.focus(); item.onSelect() }}>{item.label}</button>)}</div>}
  </div>
}
