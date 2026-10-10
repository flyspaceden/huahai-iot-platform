import { useEffect, useMemo, useRef, useState } from 'react'
import { beijingDateKey, calendarDay, type CalendarDay } from './screenCalendar'

export default function ScreenLunarCalendar({ now }: { now: Date }) {
  const key = beijingDateKey(now)
  const today = useMemo(() => calendarDay(key), [key])
  // 弹窗保留点击时的日期，避免跨午夜时打断阅读。
  const [openedDay, setOpenedDay] = useState<CalendarDay | null>(null)
  const trigger = useRef<HTMLButtonElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const current = dialog.current
    if (!openedDay || !current) return
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    if (current.showModal) current.showModal()
    else current.setAttribute('open', '')
    return () => {
      current.close?.()
      document.body.style.overflow = previousOverflow
      if (trigger.current?.isConnected) trigger.current.focus()
    }
  }, [openedDay])
  return <div className="screen-lunar-control">
    <button ref={trigger} type="button" className="screen-lunar-toggle" aria-haspopup="dialog" aria-label={`查看${today.solarLabel}黄历宜忌`} title={`${today.solarLabel} · ${today.weekday}（北京时间）`} onClick={() => setOpenedDay(today)}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 11h18"/></svg>
      农历{today.lunarLabel}
    </button>
    {openedDay && <dialog ref={dialog} className="screen-lunar-dialog" aria-labelledby="screen-lunar-title" onCancel={event => { event.preventDefault(); setOpenedDay(null) }} onClick={event => { if (event.target === event.currentTarget) setOpenedDay(null) }}>
      <header><div><small>北京时间 · {openedDay.weekday}</small><h2 id="screen-lunar-title">黄历宜忌</h2></div><button type="button" aria-label="关闭黄历" autoFocus onClick={() => setOpenedDay(null)}>×</button></header>
      <div className="screen-lunar-date"><strong>{openedDay.solarLabel}</strong><span>农历{openedDay.lunarYear}{openedDay.lunarLabel}</span></div>
      <div className="screen-lunar-sections">{([{ kind: 'yi', title: '宜', subtitle: '黄历所列宜事项', items: openedDay.yi }, { kind: 'ji', title: '忌', subtitle: '黄历所列忌事项', items: openedDay.ji }]).map(section => <section key={section.kind} className={'screen-lunar-' + section.kind} aria-label={section.subtitle}><h3><b>{section.title}</b>{section.subtitle}</h3><ul>{(section.items.length ? section.items : ['无记载']).map(item => <li key={item}>{item}</li>)}</ul></section>)}</div>
      <footer>传统黄历 · 民俗参考</footer>
    </dialog>}
  </div>
}
