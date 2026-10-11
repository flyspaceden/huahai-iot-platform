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
    <button ref={trigger} type="button" className="screen-lunar-toggle" aria-haspopup="dialog" aria-label={`查看${today.solarLabel}农事日历`} title={`${today.solarLabel} · ${today.term}（北京时间）`} onClick={() => setOpenedDay(today)}>
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><rect x="3" y="5" width="18" height="16" rx="2"/><path d="M7 3v4m10-4v4M3 11h18"/></svg>
      农历{today.lunarLabel}
    </button>
    {openedDay && <dialog ref={dialog} className="screen-lunar-dialog" aria-labelledby="screen-lunar-title" onCancel={event => { event.preventDefault(); setOpenedDay(null) }} onClick={event => { if (event.target === event.currentTarget) setOpenedDay(null) }}>
      <header><div><small>北京时间 · {openedDay.weekday}</small><h2 id="screen-lunar-title">农事日历</h2></div><button type="button" aria-label="关闭农事日历" autoFocus onClick={() => setOpenedDay(null)}>×</button></header>
      <div className="screen-farming-season"><div><small>节气农事</small><h3>{openedDay.term}</h3><p>{openedDay.agriculture.brief}</p></div><div className="screen-farming-date"><strong>{openedDay.solarLabel}</strong><span>农历{openedDay.lunarYear}{openedDay.lunarLabel}</span><small>下一节气 {openedDay.nextTerm.name}<br/>{openedDay.nextTerm.label} · 还有{openedDay.nextTerm.daysAway}天</small></div></div>
      <section className="screen-farming-care" aria-labelledby="screen-farming-care-title"><h3 id="screen-farming-care-title">{openedDay.agriculture.label}</h3><dl><div><dt>种植</dt><dd>{openedDay.agriculture.planting}</dd></div><div><dt>水产</dt><dd>{openedDay.agriculture.water}</dd></div></dl></section>
      <section className="screen-farming-story" aria-labelledby="screen-farming-story-title"><small>农事小故事</small><h3 id="screen-farming-story-title">{openedDay.agriculture.story.title}</h3><p>{openedDay.agriculture.story.text}</p></section>
      <details className="screen-farming-sources"><summary>参考资料</summary><ul>{openedDay.agriculture.sources.map(source => <li key={source.url}><a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a></li>)}</ul></details>
      <footer>农时参考，请结合当地天气、品种与生长阶段安排农事。</footer>
    </dialog>}
  </div>
}
