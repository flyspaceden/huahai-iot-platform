import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import AlertRuleEditor, { ConditionFields } from './AlertRuleEditor'
import { FarmClient, FarmRequestError } from './api/farm'
import { newCondition, type AlertLibraryRule, type AlertRuleDefinition, type RuleCondition } from './alertRuleCenterTypes'

const metrics = [{ code: 41206, label: '溶氧', unit: 'mg/L' }, { code: 41101, label: '气温', unit: '℃' }]
const original: RuleCondition = {
  op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'MIN', comparison: 'LTE', value: '0.25',
  window_seconds: 3600, minimum_samples: 12, max_gap_seconds: 300, minimum_coverage_percent: 90,
  measurement_role: '底层', point_id: 'point-a', channel_id: 'channel-a', timezone: 'Asia/Shanghai',
}

function mount(initial: RuleCondition, disabled = false, depth = 0) {
  const changed = vi.fn()
  function Editor() {
    const [value, setValue] = useState<RuleCondition>(() => structuredClone(initial))
    return <><ConditionFields value={value} onChange={next => { changed(next); setValue(next) }}
      metrics={metrics} disabled={disabled} baselines={[]} depth={depth} />
      <output aria-label="当前条件草稿">{JSON.stringify(value)}</output></>
  }
  render(<Editor />)
  return changed
}
const draft = () => JSON.parse(screen.getByLabelText('当前条件草稿').textContent || '{}') as RuleCondition
const relation = (op: RuleCondition['op'], depth = 0) => fireEvent.change(
  screen.getByLabelText('条件关系' + depth), { target: { value: op } },
)

it('单个条件转组再退回保留所有已填条件字段', () => {
  mount(original)
  relation('all')
  expect(draft()).toEqual({ op: 'all', conditions: [original] })
  relation('compare')
  expect(draft()).toEqual(original)
  expect(screen.getByLabelText('阈值（mg/L）')).toHaveValue('0.25')
  expect(screen.getByLabelText('窗口（秒）')).toHaveValue(3600)
})

it('多条组切单个条件必须明确整理，不能静默删除任一条件', () => {
  const group: RuleCondition = { op: 'all', alignment_seconds: 60,
    conditions: [original, { ...original, value: '5' }] }
  const changed = mount(group)
  relation('compare')
  expect(draft()).toEqual(group)
  expect(changed).not.toHaveBeenCalled()
  expect(screen.getByRole('alert')).toHaveTextContent('保留')
  expect(screen.getByLabelText('条件关系0')).toHaveValue('all')
})

it.each<RuleCondition>([
  { op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'DEVIATION_PERCENT', comparison: 'GT',
    value: '12.5', baseline_id: 'baseline-a', baseline_version: 3, measurement_role: '底层' },
  { op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'SPATIAL_DIFFERENCE', comparison: 'GT',
    value: '0', point_id: 'point-a', channel_id: 'channel-a', reference_point_id: 'point-b',
    reference_channel_id: 'channel-b', reference_role: '对照', alignment_seconds: 0 },
  { op: 'compare', source: 'WEATHER_FORECAST', metric_code: 41101, statistic: 'MIN', comparison: 'LT',
    value: '0', forecast_hours: 24, window_seconds: 86400, minimum_samples: 4, max_gap_seconds: 900,
    minimum_coverage_percent: 90 },
  { op: 'compare', source: 'WATER', metric_code: 41206, statistic: 'DAY_RANGE', comparison: 'GT',
    value: '2.1', timezone: 'Asia/Shanghai', minimum_samples: 8, max_gap_seconds: 300 },
])('任一满足组退回保留%s的基线、测点、时间及零值原字段', condition => {
  mount(condition)
  relation('any')
  expect(draft()).toEqual({ op: 'any', conditions: [condition] })
  relation('compare')
  expect(draft()).toEqual(condition)
})

it('用户明确移除第一条后，可保留第二条退回单条件', () => {
  const retained = { ...original, value: '5' }
  mount({ op: 'all', conditions: [original, retained] })
  relation('compare')
  expect(screen.getByRole('alert')).toBeVisible()
  fireEvent.click(screen.getAllByRole('button', { name: '移除此条件' })[0])
  expect(draft()).toEqual({ op: 'all', conditions: [retained] })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  relation('compare')
  expect(draft()).toEqual(retained)
  expect(screen.getByLabelText('阈值（mg/L）')).toHaveValue('5')
})

it('嵌套分组不被静默展开，用户逐层整理后保留原单条件', () => {
  const nested: RuleCondition = { op: 'all', conditions: [{ op: 'any', conditions: [original] }] }
  const changed = mount(nested)
  relation('compare')
  expect(draft()).toEqual(nested)
  expect(changed).not.toHaveBeenCalled()
  relation('compare', 1)
  expect(draft()).toEqual({ op: 'all', conditions: [original] })
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  relation('compare')
  expect(draft()).toEqual(original)
})

it('全部与任一互切仍保留组对齐零值、子条件及顺序', () => {
  const conditions = [original, { ...original, value: '5' }]
  mount({ op: 'all', alignment_seconds: 0, conditions })
  relation('any')
  expect(draft()).toEqual({ op: 'any', alignment_seconds: 0, conditions })
  relation('all')
  expect(draft()).toEqual({ op: 'all', alignment_seconds: 0, conditions })
})

it('重选单条件不清空草稿，空组仍可重新开始', () => {
  const changed = mount(original)
  relation('compare')
  expect(draft()).toEqual(original)
  expect(changed).not.toHaveBeenCalled()
})

it('空组转成单条件只初始化不存在的子条件', () => {
  mount({ op: 'all', conditions: [] })
  relation('compare')
  expect(draft()).toEqual(newCondition())
})

it('锁定草稿不能切换关系，原嵌套上限保持', () => {
  const changed = mount({ op: 'all', conditions: [original] }, true, 4)
  relation('compare', 4)
  expect(draft()).toEqual({ op: 'all', conditions: [original] })
  expect(changed).not.toHaveBeenCalled()
  expect(screen.getByLabelText('条件关系4')).toBeDisabled()
  expect(screen.queryByRole('button', { name: '添加分组' })).not.toBeInTheDocument()
})

it('切换保留的条件进入原CAS保存，结果未知后仍仅重试同一原请求', async () => {
  const client = new FarmClient(), onSaved = vi.fn()
  const definition: AlertRuleDefinition = { title: '本地条件保留测试', condition: original,
    severity: 'WARNING', unit_ids: ['pond-a'], sustain_seconds: 60, recovery_seconds: 60,
    stale_after_seconds: 300 }
  const rule: AlertLibraryRule = { rule_id: 'rule-a', title: definition.title, version: 7, status: 'DRAFT',
    draft_definition: definition, active_definition: null, active_version: null,
    permissions: { can_edit: true, can_activate: false } }
  const request = vi.spyOn(client, 'request')
    .mockRejectedValueOnce(new FarmRequestError('NETWORK_ERROR', '本地模拟网络中断'))
    .mockResolvedValueOnce({ ...rule, version: 8 })
  render(<AlertRuleEditor client={client} company="company-a" rule={rule} metrics={metrics}
    units={[{ unit_id: 'pond-a', name: '34号塘' }]} species={[]} canActivate={false}
    canReadBaselines={false} canReadStandards={false} onClose={vi.fn()} onSaved={onSaved} />)
  relation('all')
  relation('compare')
  expect(request).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('变更原因'), { target: { value: '核对原条件，保留全部输入' } })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  expect(await screen.findByText('保存结果未知。内容已锁定，请用原操作重试。')).toBeVisible()
  const first = request.mock.calls[0][2] as { client_command_id: string; expected_version: number;
    definition: AlertRuleDefinition }
  expect(first.definition.condition).toEqual(original)
  expect(first.expected_version).toBe(7)
  expect(first.client_command_id).toBeTruthy()
  expect(screen.getByLabelText('条件关系0')).toBeDisabled()
  relation('any')
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试' }))
  expect(await screen.findByText('草稿已保存。')).toBeVisible()
  expect(request).toHaveBeenCalledTimes(2)
  expect(request.mock.calls[1][2]).toBe(first)
  expect(first.definition.condition).toEqual(original)
  expect(onSaved).toHaveBeenCalledTimes(1)
})
