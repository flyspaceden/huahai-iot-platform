import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import ScreenCapabilities from './ScreenCapabilities'

it('lights only categories backed by authorized station observations', () => {
  const recent = new Date(Date.now() - 120000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41301, value: 28.7, unit: '℃', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41302, value: 99.5, unit: '%VWC', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41206, value: 0, quality: 'BAD', observed_at: recent },
  ]} metrics={[{ code: 41301, name: '土壤温度', unit: '℃' }, { code: 41302, name: '土壤湿度', unit: '%VWC' }]} />)
  expect(screen.getByRole('group', { name: '八类感知能力' }).querySelectorAll('button')).toHaveLength(8)
  expect(document.querySelector('.screen-capabilities-intro')).toHaveTextContent('本站 1 类有可展示读数')
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveAttribute('data-active', 'true')
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveTextContent('2 近 1 小时 · 0 较早')
  expect(screen.getByRole('button', { name: /水体/ })).toHaveAttribute('data-active', 'false')
  expect(screen.getByText('28.7 ℃')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /声纳/ }))
  expect(screen.getByText('当前没有可展示的本站观测，不使用演示值补齐。')).toBeInTheDocument()
  expect(screen.queryByText('尾/m³')).not.toBeInTheDocument()
})

it('distinguishes old and test-only readings from recent device coverage', () => {
  const old = new Date(Date.now() - 3 * 3600000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41301, value: 28.5, observed_at: old, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41206, value: 6.2, observed_at: old, source_type: 'TEST_GENERATOR', quality: 'GOOD' },
  ]} />)
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveTextContent('0 近 1 小时 · 1 较早')
  expect(screen.getByRole('button', { name: /水体/ })).toHaveTextContent('仅测试观测')
})
