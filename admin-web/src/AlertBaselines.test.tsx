import { fireEvent, render, screen } from '@testing-library/react'
import AlertBaselines from './AlertBaselines'
import { FarmClient } from './api/farm'

const metrics = [{ code: 41206, label: '溶氧', unit: 'mg/L' }]
const baseline = { baseline_id: 'baseline-a', version: 2, unit_id: 'pond-a', metric_code: 41206, value: '6', unit: 'mg/L', status: 'CONFIRMED', provenance: '已核对的合成依据', valid_from: '2026-10-22T00:00:00Z', valid_until: '2026-11-22T00:00:00Z' }
it('跨基地同号塘的基线列表与选择项显示基地、塘名，指标取同一目录', async () => {
  const client = new FarmClient(), units = [{ unit_id: 'pond-a', base_name: '甲基地', name: '34号塘' }, { unit_id: 'pond-b', base_name: '乙基地', name: '34号塘' }]
  vi.spyOn(client, 'request').mockResolvedValue({ items: [baseline, { ...baseline, baseline_id: 'baseline-b', unit_id: 'pond-b' }], metric_options: metrics, unit_options: units, permissions: {} })
  render(<AlertBaselines client={client} company="company-a" units={[]} canEdit canConfirm={false} />)
  expect(await screen.findByRole('heading', { name: '甲基地 · 34号塘 · 溶氧' })).toBeVisible(); expect(screen.getByRole('heading', { name: '乙基地 · 34号塘 · 溶氧' })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '新增基线候选' })); expect(screen.getByRole('option', { name: '甲基地 · 34号塘' })).toBeInTheDocument(); expect(screen.getByRole('option', { name: '乙基地 · 34号塘' })).toBeInTheDocument(); fireEvent.change(screen.getByLabelText('基线塘口'), { target: { value: 'pond-b' } }); expect(screen.getByLabelText('基线塘口')).toHaveValue('pond-b')
})
it('缺少位置或指标元信息时明确待核对，不把内部编号当作名称', async () => {
  const client = new FarmClient()
  vi.spyOn(client, 'request').mockResolvedValue({ items: [{ ...baseline, unit_id: 'private-unit-id', metric_code: 999999 }], metric_options: [], unit_options: [], permissions: {} })
  const { container } = render(<AlertBaselines client={client} company="company-a" units={[]} canEdit={false} canConfirm={false} />)
  expect(await screen.findByRole('heading', { name: '基地待核对 · 塘口待核对 · 指标待核对' })).toBeVisible(); expect(container.textContent).not.toContain('private-unit-id'); expect(container.textContent).not.toContain('999999'); expect(container.textContent).not.toContain('baseline-a')
})
