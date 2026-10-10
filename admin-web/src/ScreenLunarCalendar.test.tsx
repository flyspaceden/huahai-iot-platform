import {fireEvent,render,screen,within} from '@testing-library/react'
import {expect,it} from 'vitest'
import ScreenLunarCalendar from './ScreenLunarCalendar'
import {beijingDateKey,calendarDay} from './screenCalendar'

it('uses Beijing midnight and matches the HKO 2026 lunar new year date',()=>{
 expect(beijingDateKey(new Date('2026-02-16T15:59:59Z'))).toBe('2026-02-16')
 expect(beijingDateKey(new Date('2026-02-16T16:00:00Z'))).toBe('2026-02-17')
 expect(calendarDay('2026-02-17')).toMatchObject({lunarLabel:'正月初一',lunarYear:'丙午年',weekday:'星期二'})
})
it('opens real daily yi/ji lists and restores scrolling and keyboard focus',()=>{
 const previous=document.body.style.overflow;document.body.style.overflow='clip'
 const view=render(<ScreenLunarCalendar now={new Date('2026-02-17T01:00:00Z')}/>)
 try{
  const trigger=screen.getByRole('button',{name:'查看2026年2月17日黄历宜忌'})
  fireEvent.click(trigger)
  const dialog=screen.getByRole('dialog',{name:'黄历宜忌'})
  expect(within(dialog).getByText('2026年2月17日')).toBeInTheDocument()
  expect(within(dialog).getByText('农历丙午年正月初一')).toBeInTheDocument()
  expect(within(dialog).getByText('祭祀')).toBeInTheDocument()
  expect(within(dialog).getByText('嫁娶')).toBeInTheDocument()
  expect(within(dialog).getByText('传统黄历 · 民俗参考')).toBeInTheDocument()
  expect(document.body.style.overflow).toBe('hidden')
  fireEvent.click(within(dialog).getByRole('button',{name:'关闭黄历'}))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  expect(document.body.style.overflow).toBe('clip')
  expect(trigger).toHaveFocus()
 }finally{view.unmount();document.body.style.overflow=previous}
})
it('changes the trigger at Beijing midnight but keeps the date already opened for reading',()=>{
 const view=render(<ScreenLunarCalendar now={new Date('2026-02-16T15:59:59Z')}/>)
 fireEvent.click(screen.getByRole('button',{name:'查看2026年2月16日黄历宜忌'}))
 view.rerender(<ScreenLunarCalendar now={new Date('2026-02-16T16:00:00Z')}/>)
 expect(screen.getByRole('button',{name:'查看2026年2月17日黄历宜忌'})).toHaveTextContent('农历正月初一')
 expect(within(screen.getByRole('dialog')).getByText('2026年2月16日')).toBeInTheDocument()
 fireEvent.click(screen.getByRole('button',{name:'关闭黄历'}))
 fireEvent.click(screen.getByRole('button',{name:'查看2026年2月17日黄历宜忌'}))
 expect(within(screen.getByRole('dialog')).getByText('2026年2月17日')).toBeInTheDocument()
})
it('closes the modal with Escape and its backdrop',()=>{
 render(<ScreenLunarCalendar now={new Date('2026-02-17T01:00:00Z')}/>)
 const trigger=screen.getByRole('button',{name:'查看2026年2月17日黄历宜忌'})
 fireEvent.click(trigger);fireEvent(screen.getByRole('dialog'),new Event('cancel',{bubbles:true,cancelable:true}))
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
 fireEvent.click(trigger);fireEvent.click(screen.getByRole('dialog'))
 expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})
