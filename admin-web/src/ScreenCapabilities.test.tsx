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

it('shows weather coverage and authorized readings without creating an installed-device claim', () => {
  const recent = new Date(Date.now() - 30000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41104, value: 12.5, unit: 'm/s', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41103, value: 1013, unit: 'hPa', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41117, value: 1.2, unit: 'mm', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41115, value: 90, unit: '°', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
  ]} metrics={[{ code: 41104, name: '风速', unit: 'm/s' }, { code: 41103, name: '大气压力', unit: 'hPa' },
    { code: 41117, name: '雨量', unit: 'mm' }, { code: 41115, name: '风向', unit: '°' }]} />)
  const weather = screen.getByRole('button', { name: /气象/ })
  expect(weather).toHaveAttribute('data-active', 'true')
  expect(weather).toHaveTextContent('4 近 1 小时')
  fireEvent.click(weather)
  expect(screen.getByRole('heading', { name: '气象感知' })).toBeInTheDocument()
  expect(screen.getByText('12.5 m/s')).toBeInTheDocument()
  expect(screen.getByText('1013 hPa')).toBeInTheDocument()
  expect(screen.getByText('1.2 mm')).toBeInTheDocument()
  expect(screen.getByText('90 °')).toBeInTheDocument()
  expect(screen.getByText(/不代表对应设备已安装或通过标定/)).toBeInTheDocument()
})

it('does not light weather with missing, invalidated or bad readings', () => {
  render(<ScreenCapabilities observations={[
    { metric_code: 41104, value: 3, quality: 'BAD' },
    { metric_code: 41103, value: 1013, invalidated: true, quality: 'GOOD' },
    { metric_code: 41117, value: null, quality: 'MISSING' },
  ]} />)
  const weather = screen.getByRole('button', { name: /气象/ })
  expect(weather).toHaveAttribute('data-active', 'false')
  fireEvent.click(weather)
  expect(screen.getByText('当前没有可展示的本站观测，不使用演示值补齐。')).toBeInTheDocument()
})
