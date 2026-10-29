import { render, screen, within } from '@testing-library/react'
import QualityWeatherObserved, { validWeatherObserved } from './QualityWeatherObserved'
import type { QualityEnvironmentChannel, QualityWeatherObserved as ObservedSummary } from './qualityReportTypes'

const values = { sample_count: 3, valid_count: 2, excluded_count: 1, minimum: '0', maximum: '31.50', mean: '15.75', range: '31.50', last_value: '31.50', last_at: '2026-10-29T00:00:00Z' }
export function observedFixture(): ObservedSummary {
  const channel: QualityEnvironmentChannel = { ...values, key: 'temperature-point-1', label: '气温探头一', metric_code: 41201, unit: '℃', point_id: 'point1', channel_id: 'ch1', source_version: 2, config_revision: 4, statistic_kind: 'SAMPLE_VALUES', statistic_note: '样本均值，不是时间加权均值；未补缺测', daily: [{ ...values, date: '2026-10-29', hours: [{ ...values, name: '08时（+0800）' }] }] }
  return { scope: 'CONFIGURED_GOVERNED_ENVIRONMENT_METRICS', sample_count: 6, valid_samples: 4, basis: '各基地配置生效窗内可证归属的环境实测，不代表塘水质或预报', stations: [{ station_id: 'base', station_name: '海湾基地', business_timezone: 'Asia/Shanghai', time_zone_basis: 'REPORT_SNAPSHOT', timezone_version: null, state: 'AVAILABLE', source_coverage_state: 'PARTIAL', source_coverage_note: '仅表示来源配置生效窗覆盖，不代表采样无缺测', source_versions: 1, sample_count: 6, valid_samples: 4, excluded_samples: 2, daily_state: 'KNOWN', channels: [channel, { ...channel, key: 'wind-point-2', label: '风向探头二', metric_code: 41804, unit: '°', point_id: 'point2', statistic_kind: 'RAW_LAST_ONLY', statistic_note: '仅呈现末次原始值，不计算方向均值或振幅', last_value: '350' }] }] }
}
it('基地环境与塘水质分开，每测点日时记录独立，非线性仅末值不露伪均值', () => {
  const observed = observedFixture(), before = structuredClone(observed); render(<QualityWeatherObserved observed={observed} />)
  expect(screen.getByText(observed.basis)).toBeInTheDocument(); expect(screen.getByText(/配置生效窗覆盖，不代表采样无缺测/)).toBeInTheDocument()
  const temperature = screen.getByText('气温探头一 · 2 条有效采样').closest('details')!, wind = screen.getByText('风向探头二 · 2 条有效采样').closest('details')!
  expect(within(temperature).getAllByRole('columnheader', { name: '样本均值', hidden: true })).toHaveLength(2)
  expect(within(temperature).getAllByText('0 ℃')).toHaveLength(3); expect(within(temperature).getByText('2026-10-29 · 08时（+0800）')).toBeInTheDocument()
  expect(within(wind).queryByText('样本均值')).not.toBeInTheDocument(); expect(within(wind).getAllByText('350 °')).toHaveLength(1); expect(within(wind).queryByText('15.75 °')).not.toBeInTheDocument()
  expect(observed).toEqual(before)
})
it('旧版未收录与配置无数据区分，时区未知不凭当前目录补日期', () => {
  const view = render(<QualityWeatherObserved />); expect(screen.getByText('本版未收录基地环境实测。')).toBeInTheDocument(); expect(screen.queryByText(/未配置/)).not.toBeInTheDocument()
  const observed = observedFixture(); Object.assign(observed.stations[0], { business_timezone: null, daily_state: 'TIME_ZONE_UNKNOWN', state: 'NO_PROVABLE_OBSERVATIONS' }); observed.stations[0].channels[0].daily = []
  view.rerender(<QualityWeatherObserved observed={observed} />); expect(screen.getByText(/没有可证明归属的环境采样/)).toBeInTheDocument(); expect(screen.getByText('当地时区未知，本版未分日统计。')).toBeInTheDocument(); expect(screen.getAllByText(/2026-10-29T00:00:00Z（当地时区未知）/)).toHaveLength(2)
})
it('新字段不完整不被当空环境目录或安全，旧版undefined仍可读', () => {
  expect(validWeatherObserved(undefined)).toBe(true); expect(validWeatherObserved(observedFixture())).toBe(true)
  const numeric = observedFixture(); numeric.stations[0].channels[0].last_value = 0; expect(validWeatherObserved(numeric)).toBe(true)
  const observed = observedFixture(); (observed.stations[0].channels[0] as unknown as Record<string, unknown>).daily = undefined
  expect(validWeatherObserved(observed)).toBe(false)
})
it('测点依据显示冻结排除原因和计数，未知英文中文兜底且文本转义不改原资料', () => {
  const observed = observedFixture()
  observed.stations[0].channels[0].excluded_reasons = { '测试来源，未纳现场统计': 1, UNVERIFIED: 0, '<现场待核>': 0 }
  const before = structuredClone(observed), view = render(<QualityWeatherObserved observed={observed} />)
  const channel = screen.getByText('气温探头一 · 2 条有效采样').closest('details')!, basis = within(channel).getByText('测点依据').closest('details')!
  expect(within(basis).getByText('排除原因')).toBeInTheDocument()
  expect(within(basis).getByText('测试来源，未纳现场统计（1 条）')).toBeInTheDocument()
  expect(within(basis).getByText('来源或质量待核（0 条）')).toBeInTheDocument()
  expect(within(basis).queryByText(/UNVERIFIED/)).not.toBeInTheDocument()
  expect(within(basis).getByText('<现场待核>（0 条）')).toBeInTheDocument()
  expect(view.container.innerHTML).toContain('&lt;现场待核&gt;')
  expect(observed).toEqual(before)
  view.rerender(<QualityWeatherObserved observed={observedFixture()} />)
  expect(screen.queryByText('排除原因')).not.toBeInTheDocument()
})
it('排除原因可选对象只接受非负整数计数，旧版缺失和空对象不被拒绝', () => {
  const observed = observedFixture(), channel = observed.stations[0].channels[0] as unknown as Record<string, unknown>
  expect(validWeatherObserved(observed)).toBe(true)
  channel.excluded_reasons = {}; expect(validWeatherObserved(observed)).toBe(true)
  channel.excluded_reasons = { '现场待核': 0 }; expect(validWeatherObserved(observed)).toBe(true)
  for (const invalid of [null, [], '未提供', 1, { '现场待核': -1 }, { '现场待核': 1.5 }, { '现场待核': '1' }, { '现场待核': NaN }, { '现场待核': Infinity }, { '现场待核': true }]) {
    channel.excluded_reasons = invalid
    expect(validWeatherObserved(observed), String(invalid)).toBe(false)
  }
})
