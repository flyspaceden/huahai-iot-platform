import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import DemoCapabilities, { capabilityReading, parseDemoCapabilities } from './DemoCapabilities'
import type { DemoCapability, Station, TelemetryRecord } from './types'

const base: DemoCapability = { category: 'soil', label: '土壤', observed_at: '2026-09-05T12:00:00Z', interval_seconds: 300, source_type: 'TEST_GENERATOR', data_truth: 'TEST_ONLY', scenario_only: true, fields: [{ key: 'demo.soil.moisture', label: '土壤水分', unit: '%', value: 41.5 }], summary: '联调示例，非现场检测结论' }
const station: Station = { code: 'yangjiang_station_01', name: '阳江基地', organization: '华海', status: 'ACTIVE', source: 'TEST_GENERATOR', freshness: '', gatewayCount: 1, sensorCount: 12, demoCapabilities: [base, { ...base, category: 'image', label: '图像', fields: [{ key: 'demo.image.cover', label: '绿色覆盖比例', unit: '%', value: 72 }], preview: { kind: 'image_grid', values: [0.2, 0.4, 0.6, 0.8] } }] }
const reading: TelemetryRecord = { id: 'td-1', stationCode: station.code, sensorCode: 'sensor-1', metric: '41201 · 水温 ℃', metricCode: 41201, rawValue: '24.8', value: '30', observedAt: '2026-09-05T11:55:00Z', kind: '实时', source: 'TEST_GENERATOR' }
afterEach(cleanup)
describe('八类联调场景', () => {
  it('独立展示类别、字段和中文联调边界，按选项展示结构化示意', () => {
    render(<DemoCapabilities station={station} telemetry={[]} />)
    expect(screen.getByRole('heading', { name: '八类联调场景' })).toBeInTheDocument()
    expect(screen.getByText('41.5 %')).toBeInTheDocument()
    expect(screen.getByText(/不计入传感器数量/)).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('联调场景类别'), { target: { value: 'image' } })
    expect(screen.getByText('72 %')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: '联调示意图，非现场影像' })).toBeInTheDocument()
    expect(screen.queryByText('41.5 %')).not.toBeInTheDocument()
    expect(station.sensorCount).toBe(12)
  })
  it('已有协议值只用同站原始遥测，不用更正值或扩展值冒充', () => {
    const field = { key: 'protocol.41201', protocol_code: 41201, label: '水温', unit: '℃', value: 99 }
    expect(capabilityReading(field, base, station.code, [reading])).toEqual({ value: '24.8', time: reading.observedAt, referenced: true })
    expect(capabilityReading(field, base, 'other', [reading])).toEqual({ value: '未读取', time: '', referenced: true })
    expect(capabilityReading({ ...base.fields[0], value: null }, base, station.code, [])).toEqual({ value: '未读取', time: '', referenced: false })
    expect(capabilityReading({ ...base.fields[0], value: 0 }, base, station.code, []).value).toBe('0')
  })
  it('基地切换无扩展则隐藏，刷新使用新的持久化值', () => {
    const view = render(<DemoCapabilities station={station} telemetry={[]} />)
    view.rerender(<DemoCapabilities station={{ ...station, demoCapabilities: [{ ...base, fields: [{ ...base.fields[0], value: 42 }] }] }} telemetry={[]} />)
    expect(screen.getByText('42 %')).toBeInTheDocument()
    view.rerender(<DemoCapabilities station={{ ...station, code: 'other', demoCapabilities: [] }} telemetry={[]} />)
    expect(screen.queryByText('八类联调场景')).not.toBeInTheDocument()
  })
  it('拒绝来源伪装、不支持类别、脚本型预览及越界数值', () => {
    expect(parseDemoCapabilities([undefined, { ...base, source_type: 'DEVICE' }, { ...base, category: '__proto__' }])).toEqual([])
    const [parsed] = parseDemoCapabilities([{ ...base, preview: { kind: 'image_grid', values: [0, 2] }, fields: [{ ...base.fields[0], value: Infinity }] }])
    expect(parsed.fields[0].value).toBeNull()
    expect(parsed.preview).toBeUndefined()
    expect(parseDemoCapabilities([base, base])).toHaveLength(1)
    expect(parseDemoCapabilities([{ ...base, preview: { kind: 'svg', values: [], html: '<script>bad</script>' } }])[0].preview).toBeUndefined()
  })
})
