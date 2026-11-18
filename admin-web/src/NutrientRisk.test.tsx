import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import AlertRuleEditor from './AlertRuleEditor'
import AlertRuleWorkspace from './AlertRuleWorkspace'
import type { FarmClient } from './api/farm'
import type { RiskTemplate } from './alertRuleCenterTypes'
const template: RiskTemplate = {
  code: 'AMMONIA', title: '氨氮相关风险', summary: 'pH与水温共同达到配置条件，不代表已测得氨氮。', limitation: '间接风险推断',
  definition: { title: '氨氮相关风险', risk_profile: 'AMMONIA', risk_basis: '', severity: 'WARNING', unit_ids: [], condition: { op: 'all', conditions: [
    { op: 'compare', source: 'WATER', metric_code: 41202, statistic: 'LATEST', comparison: 'GTE', value: '' },
    { op: 'compare', source: 'WATER', metric_code: 41201, statistic: 'LATEST', comparison: 'GTE', value: '' },
  ] } },
}
const metrics = [{ code: 41202, label: 'pH', unit: 'pH' }, { code: 41201, label: '水温', unit: '℃' }]
const unit = { unit_id: 'pond-a', name: '测试塘', base_name: '测试基地' }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ organizationPath: (_: string, p: string) => p, request }) as unknown as FarmClient
it('风险方案保留塘口与依据，不填示例阈值或自动启用', async () => {
  const request = vi.fn(async (_path, _method, body) => ({ rule_id: 'r1', version: 1, draft_definition: body.definition }))
  render(<AlertRuleEditor client={clientFor(request)} company="org" rule={null} metrics={metrics} riskTemplates={[template]} units={[unit]} species={[]} canActivate canReadBaselines={false} canReadStandards={false} onClose={vi.fn()} onSaved={vi.fn()} />)
  fireEvent.click(screen.getByRole('checkbox', { name: '测试基地 · 测试塘' }))
  fireEvent.change(screen.getByLabelText('规则用途'), { target: { value: 'AMMONIA' } })
  expect(screen.getByRole('checkbox', { name: '测试基地 · 测试塘' })).toBeChecked()
  expect(screen.getByLabelText('等级')).toHaveValue('WARNING')
  expect(within(screen.getByLabelText('等级')).queryByText('紧急')).toBeNull()
  expect(screen.getByLabelText('阈值（pH）')).toHaveValue('')
  fireEvent.change(screen.getByLabelText('阈值与持续时间依据'), { target: { value: '本塘参数待审核' } })
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '保存风险草稿' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await screen.findByText('草稿已保存。')
  expect(request).toHaveBeenCalledTimes(1)
  expect(request.mock.calls[0][2].definition).toMatchObject({ risk_profile: 'AMMONIA', risk_basis: '本塘参数待审核', unit_ids: ['pond-a'] })
  expect(request.mock.calls[0][2].definition.sustain_seconds).toBeUndefined()
})
it('现有原因弹窗展示冻结风险依据，恢复不冒充浓度达标', async () => {
  const event = { alert_id: 'risk-a', unit_id: unit.unit_id, alert_type: 'RULE', type_label: '氨氮相关风险', severity: 'WARNING', status: 'RECOVERED', test_only: false }
  const request = vi.fn(async path => path.endsWith('/alert-overview')
    ? { summary: { abnormal_units: 1 }, units: [unit], rules: [], active_alerts: [event] }
    : { ...event, read_only: true, location_label: '测试塘', summary: { current_value: null, metric_label: '氨氮相关风险', unit: '' }, risk_assessment: { nature: 'INDIRECT_RISK', summary: '当时pH和水温达到条件', recommendation: '同步复测总氨氮', limitation: '不代表浓度或超标概率', basis: '当时阈值依据' }, condition_result: null, evidence: {} })
  render(<AlertRuleWorkspace client={clientFor(request)} company="org" stations={[]} units={[unit]} species={[]} permissions={['iot.alerts.read']} local={false} onDevices={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看原因' }))
  const panel = await screen.findByLabelText('风险分析')
  expect(within(panel).getByText('当时pH和水温达到条件')).toBeVisible()
  expect(within(panel).getByText('风险触发条件已解除，不代表检测合格。')).toBeVisible()
})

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
