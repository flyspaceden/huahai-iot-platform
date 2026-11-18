import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import type { FarmClient } from './api/farm'
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ organizationPath: (_: string, p: string) => p, request }) as unknown as FarmClient
it('列表优先展示风险依据，不把空浓度说成缺测，完整解释仍可打开', async () => {
  const { default: PondAlertCenter } = await import('./PondAlertCenter')
  const request = vi.fn(async () => ({ items: [{ alert_id: 'risk-list', unit_id: 'pond-a', station_id: 'base-a', base_name: '合成基地', pond_code: '34', pond_name: '34号塘', alert_type: 'RULE', type_label: '氨氮相关风险', metric_label: '氨氮相关风险', severity: 'WARNING', status: 'ACTIVE', source_type: 'DEVICE', test_only: false, value: null, threshold_text: '氨氮相关风险', risk_assessment: { nature: 'INDIRECT_RISK', summary: 'pH与水温的组合条件已满足，仍需复测总氨氮。' } }], has_more: false, health: { evaluation_state: 'RUNNING', monitored_units: 1, units_without_sensors: 0, stale_units: 0, rule_count: 1, unknown_sensor_units: 0, unconfigured_units: 0, standard_incomplete_units: 0, standard_conflict_units: 0 } }))
  const explain = vi.fn()
  render(<PondAlertCenter client={clientFor(request)} company="org" allowed onExplanation={explain} />)
  expect(await screen.findByText('pH与水温的组合条件已满足，仍需复测总氨氮。')).toBeVisible()
  expect(screen.getByText('间接风险推断')).toBeVisible()
  expect(screen.queryByText('当前读数不可用')).toBeNull()
  expect(screen.getAllByText('氨氮相关风险')).toHaveLength(1)
  fireEvent.click(screen.getByRole('button', { name: '查看原因' }))
  expect(explain).toHaveBeenCalledWith('risk-list')
})
