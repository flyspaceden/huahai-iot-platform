import {fireEvent,render,screen,within} from '@testing-library/react'
import {expect,it} from 'vitest'
import ScreenLunarCalendar from './ScreenLunarCalendar'
import {beijingDateKey,calendarDay} from './screenCalendar'

it('uses Beijing midnight and matches the HKO 2026 lunar new year date',()=>{
 expect(beijingDateKey(new Date('2026-02-16T15:59:59Z'))).toBe('2026-02-16')
 expect(beijingDateKey(new Date('2026-02-16T16:00:00Z'))).toBe('2026-02-17')
 expect(calendarDay('2026-02-17')).toMatchObject({lunarLabel:'正月初一',lunarYear:'丙午年',weekday:'星期二'})
})
it('opens seasonal farming and stories instead of yi/ji, restoring focus',()=>{
 const previous=document.body.style.overflow;document.body.style.overflow='clip'
 const view=render(<ScreenLunarCalendar now={new Date('2026-02-17T01:00:00Z')}/>)
 try{
  const trigger=screen.getByRole('button',{name:'查看2026年2月17日农事日历'})
  fireEvent.click(trigger)
  const dialog=screen.getByRole('dialog',{name:'农事日历'})
  expect(within(dialog).getByText('2026年2月17日')).toBeInTheDocument()
  expect(within(dialog).getByText('农历丙午年正月初一')).toBeInTheDocument()
  expect(within(dialog).getByRole('heading',{name:'立春'})).toBeInTheDocument()
  expect(within(dialog).getByText('种植')).toBeInTheDocument()
  expect(within(dialog).getByText('水产')).toBeInTheDocument()
  expect(within(dialog).getByText('农事小故事')).toBeInTheDocument()
  expect(within(dialog).queryByText('嫁娶')).not.toBeInTheDocument()
  expect(within(dialog).queryByText('黄历宜忌')).not.toBeInTheDocument()
  expect(document.body.style.overflow).toBe('hidden')
  fireEvent.click(within(dialog).getByRole('button',{name:'关闭农事日历'}))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(document.body.style.overflow).toBe('clip')
  expect(trigger).toHaveFocus()
 }finally{view.unmount();document.body.style.overflow=previous}
})
it('changes the trigger at Beijing midnight but keeps the date already opened for reading',()=>{
 const view=render(<ScreenLunarCalendar now={new Date('2026-02-16T15:59:59Z')}/>)
 fireEvent.click(screen.getByRole('button',{name:'查看2026年2月16日农事日历'}))
 view.rerender(<ScreenLunarCalendar now={new Date('2026-02-16T16:00:00Z')}/>)
 expect(screen.getByRole('button',{name:'查看2026年2月17日农事日历'})).toHaveTextContent('农历正月初一')
 expect(within(screen.getByRole('dialog')).getByText('2026年2月16日')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'关闭农事日历'}))
 fireEvent.click(screen.getByRole('button',{name:'查看2026年2月17日农事日历'}))
 expect(within(screen.getByRole('dialog')).getByText('2026年2月17日')).toBeInTheDocument()
})
it('closes the modal with Escape and its backdrop',()=>{
 render(<ScreenLunarCalendar now={new Date('2026-02-17T01:00:00Z')}/>)
 const trigger=screen.getByRole('button',{name:'查看2026年2月17日农事日历'})
 fireEvent.click(trigger);fireEvent(screen.getByRole('dialog'),new Event('cancel',{bubbles:true,cancelable:true}))
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
 fireEvent.click(trigger);fireEvent.click(screen.getByRole('dialog'))
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('advances farming at the solar-term date and handles the next year',()=>{
 expect(calendarDay('2026-10-07').term).toBe('秋分')
 expect(calendarDay('2026-10-08').term).toBe('寒露')
 expect(calendarDay('2026-10-10').nextTerm).toMatchObject({name:'霜降',key:'2026-10-23',daysAway:13})
 expect(calendarDay('2026-12-31').nextTerm).toMatchObject({name:'小寒',key:'2027-01-05',label:'2027年1月5日',daysAway:5})
})
it('uses seasonal farming throughout the year and rotates the short story by date',()=>{
 const terms=new Set<string>()
 for(let m=1;m<=12;m++) for(let d=1;d<=28;d++) {
  const day=calendarDay(`2026-${String(m).padStart(2,'0')}-${String(d).padStart(2,'0')}`)
  terms.add(day.term)
  expect(day.agriculture.planting).toBeTruthy();expect(day.agriculture.water).toBeTruthy()
  expect(day.agriculture.story.text).toBeTruthy();expect(day.agriculture.sources.length).toBeGreaterThan(1)
 }
 expect(terms.size).toBe(24)
 expect(calendarDay('2026-10-10').agriculture.story.title).not.toBe(calendarDay('2026-10-11').agriculture.story.title)
 expect(calendarDay('2026-10-10').agriculture.label).toBe('秋收与秋种')
 expect(calendarDay('2026-01-01').agriculture.label).toBe('越冬与养护')
})
