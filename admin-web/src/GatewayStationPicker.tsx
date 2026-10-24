import { useEffect, useId, useRef, useState } from 'react'
import type { GatewayStation } from './GatewayStationCreate'
import { addressText } from './StationAddressFields'

export default function GatewayStationPicker({ stations, selected, onSelect }: { stations: GatewayStation[]; selected?: GatewayStation; onSelect: (id: string) => void }) {
  const [open, setOpen] = useState(false), [active, setActive] = useState(0)
  const [above, setAbove] = useState(false), [height, setHeight] = useState(320)
  const root = useRef<HTMLDivElement>(null), trigger = useRef<HTMLButtonElement>(null)
  const id = useId(), options = [undefined, ...stations]
  const choose = (index: number) => { onSelect(options[index]?.id ?? ''); setOpen(false); trigger.current?.focus() }
  const show = () => {
    const rect = root.current?.getBoundingClientRect()
    if (rect) {
      const below = window.innerHeight - rect.bottom, useAbove = below < 200 && rect.top > below
      setAbove(useAbove); setHeight(Math.max(0, Math.min(400, (useAbove ? rect.top : below) - 12)))
    }
    setActive(Math.max(0, options.findIndex(s => s?.id === selected?.id))); setOpen(true)
  }
  useEffect(() => {
    if (!open) return
    const outside = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node)) setOpen(false) }
    const resized = () => setOpen(false)
    const scrolled = (event: Event) => { if (!(event.target instanceof Node) || !root.current?.contains(event.target)) setOpen(false) }
    document.addEventListener('pointerdown', outside)
    window.addEventListener('resize', resized); window.addEventListener('scroll', scrolled, true)
    return () => { document.removeEventListener('pointerdown', outside); window.removeEventListener('resize', resized); window.removeEventListener('scroll', scrolled, true) }
  }, [open])
  useEffect(() => {
    if (open) document.getElementById(`${id}-option-${active}`)?.scrollIntoView?.({ block: 'nearest' })
  }, [id, active, open])
  const keyboard = (event: React.KeyboardEvent) => {
    if (['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter', ' '].includes(event.key)) {
      event.preventDefault()
      if (!open) { show(); return }
      if (event.key === 'Enter' || event.key === ' ') choose(active)
      else setActive(index => event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : Math.max(0, Math.min(options.length - 1, index + (event.key === 'ArrowDown' ? 1 : -1))))
    } else if (event.key === 'Escape' || event.key === 'Tab') setOpen(false)
  }
  return <div ref={root} className={`gateway-station-selector ${above ? 'opens-above' : ''}`}>
    <span id={`${id}-label`} className="gateway-station-label">所属基地</span>
    <button ref={trigger} type="button" role="combobox" aria-labelledby={`${id}-label`} aria-controls={`${id}-list`} aria-expanded={open} aria-haspopup="listbox" aria-activedescendant={open && options[active] !== undefined ? `${id}-option-${active}` : open && active === 0 ? `${id}-option-0` : undefined} className={`gateway-station-trigger ${selected ? 'has-selection' : ''}`} onClick={() => open ? setOpen(false) : show()} onKeyDown={keyboard}>
      <span>{selected?.name ?? '点击选择所属基地'}</span><svg viewBox="0 0 20 20" width="20" height="20" aria-hidden="true"><path d="m5 7 5 5 5-5" fill="none" stroke="currentColor" strokeWidth="2" /></svg>
    </button>
    {open && <div className="gateway-station-menu" style={{ maxHeight: height }}><div id={`${id}-list`} role="listbox" aria-label="可选基地">
      {options.map((station, index) => <div key={station?.id ?? 'none'} id={`${id}-option-${index}`} role="option" aria-selected={station?.id === selected?.id} className={`gateway-station-option ${active === index ? 'highlighted' : ''}`} onPointerMove={() => setActive(index)} onClick={() => choose(index)}>
        <div><strong>{station?.name ?? '暂不选择基地'}</strong>{station && !station.selectionOnly && <small>{addressText(station) || '地址未填写'}</small>}</div><span className="gateway-station-check" aria-hidden="true">{station?.id === selected?.id ? '✓' : ''}</span>
      </div>)}
    </div>{height > 140 && <p className="gateway-station-menu-footer">{stations.length ? `可选择 ${stations.length} 个授权基地` : '没有匹配的基地，请调整上方筛选或新建基地。'}</p>}</div>}
  </div>
}
