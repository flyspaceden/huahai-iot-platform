import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import { ScreenAlertOverview, ScreenSensorOverview } from './CommandScreenPanels'

it('prioritizes severe alerts, bounds the main screen summary and keeps every alert reachable', () => {
  const open = vi.fn()
  render(<ScreenAlertOverview snapshot={{alerts:[{alert_id:'a',title:'普通告警',severity:'WARNING'},{alert_id:'b',title:'严重告警',severity:'HIGH'},{alert_id:'c',title:'其他告警'},{alert_id:'d',title:'更多告警'}]}} water={null} readError="" unavailable="" onDetails={open}/>)
  const rows = screen.getAllByRole('button').filter(row => row.className === 'command-alert-item')
  expect(rows).toHaveLength(3)
  expect(rows[0]).toHaveTextContent('严重告警')
  expect(screen.getByRole('region', {name:'预警与处置'})).toHaveAttribute('data-level','critical')
  fireEvent.click(screen.getByRole('button', {name:'查看全部预警与处置（4）'}))
  expect(open).toHaveBeenCalledOnce()
})

it('shows unknown instead of zero or normal when the alert feed is unavailable', () => {
  render(<ScreenAlertOverview snapshot={{alerts:[],module_status:{alerts:'UNAVAILABLE'}}} water={null} readError="" unavailable="" onDetails={vi.fn()}/>)
  expect(screen.getAllByText('—')).toHaveLength(2)
  expect(screen.queryByText('0')).not.toBeInTheDocument()
  expect(screen.getByText('状态待核验')).toBeVisible()
  expect(screen.queryByText('当前无待处置记录')).not.toBeInTheDocument()
})

it('pages physical readings, preserves small values and hides invalidated measurements', () => {
  const observations = Array.from({length:7},(_,index)=>({gateway_id:'g',channel_id:String(index),metric_code:index,value:index ? index : 0.000123,quality:'SUSPECT',observed_at:new Date().toISOString(),invalidated:index === 1}))
  render(<ScreenSensorOverview observations={observations} channels={[]} metrics={[]} message="" onDetails={vi.fn()}/>)
  expect(screen.getByText('0.000123')).toBeVisible()
  expect(screen.getByText('观测已作废')).toBeVisible()
  expect(screen.getByText('1 / 2')).toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:'下一组传感器'}))
  expect(screen.getByText('2 / 2')).toBeVisible()
  expect(screen.queryByText('0.000123')).not.toBeInTheDocument()
})
