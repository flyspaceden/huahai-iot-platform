import { expect, it } from 'vitest'
import { buildReadings } from './PlatformTelemetry'
import { probeReferenceName } from './probeReference'

it('只有现场探头的氮磷钾标参考值，化验、演示和其他指标不变', () => {
  expect([41307, '41308', 41309].map(code => probeReferenceName(code, 'DEVICE'))).toEqual(['氮（参考值）', '磷（参考值）', '钾（参考值）'])
  expect(probeReferenceName(41307, 'LAB')).toBeUndefined()
  expect(probeReferenceName(41307, 'TEST_GENERATOR')).toBeUndefined()
  expect(probeReferenceName(41302, 'DEVICE')).toBeUndefined()
  const reading = (source_type: string) => buildReadings([{ gateway_id: 'g', channel_id: 'c', metric_code: 41307, value_text: '6', source_type, observed_at: new Date().toISOString() }], [{ code: 41307, name: '速效氮', unit: 'mg/kg' }], [])[0].metricName
  expect(reading('DEVICE')).toBe('氮（参考值）')
  expect(reading('TEST_GENERATOR')).toBe('速效氮')
})
