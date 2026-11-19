import { render, screen } from '@testing-library/react'
import { TimeText, shortDateTime } from './timeText'

const now = new Date('2026-11-20T08:00:00+08:00')

it('完整 ISO 时间显示为东八区短格式，跨年带年份，非时间文字原样返回', () => {
  expect(shortDateTime('2026-11-20T02:57:59.141244+08:00', now)).toBe('11-20 02:57:59')
  expect(shortDateTime('2026-11-19T18:57:59Z', now)).toBe('11-20 02:57:59')
  expect(shortDateTime('2025-12-31T23:00:00+08:00', now)).toBe('2025-12-31 23:00:00')
  expect(shortDateTime('2026-11-20T09:30', now)).toBe('11-20 09:30:00')
  expect(shortDateTime('2026-11-20 09:30', now)).toBe('2026-11-20 09:30')
  expect(shortDateTime('尚未提交', now)).toBe('尚未提交')
  expect(shortDateTime('', now)).toBe('—')
  expect(shortDateTime(null, now)).toBe('—')
})

it('时间单元格把完整原文放进 title', () => {
  render(<TimeText value="2026-11-20T02:57:59.141244+08:00" />)
  const cell = screen.getByTitle('2026-11-20T02:57:59.141244+08:00')
  expect(cell.tagName).toBe('TIME')
  expect(cell).toHaveAttribute('dateTime', '2026-11-20T02:57:59.141244+08:00')
  expect(cell.textContent).toMatch(/^(2026-)?11-20 02:57:59$/)
})
