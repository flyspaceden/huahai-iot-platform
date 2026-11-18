import { fireEvent, render, screen, within } from '@testing-library/react'
import { vi, expect, it } from 'vitest'
import { TemplateEditor } from './SensorTemplateWorkspace'
import type { Draft } from './SensorTemplateWorkspace'
import type { ProtocolMetric } from './types'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const draft: Draft = {
  draft_id: 'weather-draft', revision: 1, status: 'DRAFT', template_id: 'weather', organization_id: 'org',
  manufacturer: '待人工确认', model_name: '气象站', source_ref: 'manual', description: '', evidence: [],
  unresolved_issues: ['寄存器507的PM/CO2选配待确认'], sample_frames: [],
  candidate: { template_id: 'weather', version: 1, source_ref: 'manual', blocks: [{ block_id: 'read-1', function: 3, start: 500, count: 16 }],
    outputs: [
      { channel_key: 'weather_variant_3_507', metric_code: 0, unit: '', block_id: 'read-1', register_offset: 7, data_type: 'u16', byte_order: 'AB', scale: 1, offset: 0, reject_negative: false },
      { channel_key: 'weather_41104_3_500', metric_code: 41104, unit: 'm/s', block_id: 'read-1', register_offset: 0, data_type: 'u16', byte_order: 'AB', scale: .1, offset: 0, reject_negative: false },
    ] },
}
const metrics: ProtocolMetric[] = [{ code: '41111', name: 'PM2.5', unit: 'μg/m³', status: '生效', version: 'v2.1+weather', source: 'DEVICE' }, { code: '41104', name: '风速', unit: 'm/s', status: '生效', version: 'v2.1+weather', source: 'DEVICE' }]
const props = { organizationId: 'org', metrics, gateways: [], draft, inline: true, onClose: vi.fn(), onDone: vi.fn(), onPublished: vi.fn() }

it('makes ambiguous weather modules readable and opens the review fields without publishing', () => {
  render(<TemplateEditor {...props} />)
  expect(screen.getByRole('region', { name: '气象选配待确认' })).toHaveTextContent('1 项 PM／CO₂')
  expect(within(screen.getByRole('region', { name: '当前识别结果' })).getByText('PM／CO₂选配待确认（寄存器 507）')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '核对选配指标' }))
  const variant = screen.getByRole('group', { name: /测量指标 1 · PM／CO₂/ })
  fireEvent.change(within(variant).getByLabelText('平台指标'), { target: { value: '41111' } })
  expect(screen.queryByRole('region', { name: '气象选配待确认' })).not.toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: '当前识别结果' })).getByText('PM2.5（μg/m³）')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})

it('allows an uninstalled optional module to be removed while retaining the source and review gate', () => {
  render(<TemplateEditor {...props} />)
  fireEvent.click(screen.getByRole('button', { name: '核对选配指标' }))
  fireEvent.click(within(screen.getByRole('group', { name: /测量指标 1 · PM／CO₂/ })).getByRole('button', { name: '移除此指标' }))
  expect(screen.queryByRole('region', { name: '气象选配待确认' })).not.toBeInTheDocument()
  expect(within(screen.getByRole('region', { name: '当前识别结果' })).getByText('风速（m/s）')).toBeInTheDocument()
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue('寄存器507的PM/CO2选配待确认')
  expect(screen.getByRole('button', { name: '确认读数并继续接入' })).toBeDisabled()
  expect(mutate).not.toHaveBeenCalled()
})
