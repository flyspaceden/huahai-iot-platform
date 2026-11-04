import { act, fireEvent, render, screen, within } from '@testing-library/react'
import PondAlertRules from './PondAlertRules'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { PondAlertSettings } from './pondAlertTypes'
import { announceSpeciesAlertChange } from './speciesAlertEvents'

const initial: PondAlertSettings = { unit_id: 'pond-a', version: 0, rules: [], notification_policy: { mode: 'DISABLED', recipient_user_ids: [], repeat_seconds: null }, metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }], channels: { screen: 'AVAILABLE', miniapp: 'CONFIGURATION_REQUIRED' } }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const units = [{ unit_id: 'pond-a', name: '34号塘' }]
async function choose() { fireEvent.change(screen.getByRole('combobox', { name: '规则塘口' }), { target: { value: 'pond-a' } }); await screen.findByRole('button', { name: '添加指标规则' }) }

it('无预设养殖阈值；用户设置规则、全员授权通知和重复分钟后带版本幂等保存', async () => {
  const request = vi.fn().mockResolvedValueOnce(initial).mockImplementationOnce(async (_path, _method, body) => ({ ...initial, ...body, unit_id: 'pond-a', version: 1 }))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); expect(screen.getByText('尚未设置指标规则，不预设养殖阈值。')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '添加指标规则' }))
  expect(screen.getByRole('spinbutton', { name: '规则1异常下限' })).toHaveValue(null)
  expect(screen.getByRole('spinbutton', { name: '规则1数据中断（秒）' })).toHaveValue(null)
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1异常下限' }), { target: { value: '2.5' } })
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1数据中断（秒）' }), { target: { value: '180' } })
  fireEvent.click(screen.getByRole('checkbox', { name: '通知所有有权查看本塘预警的人' }))
  fireEvent.change(screen.getByRole('spinbutton', { name: '持续异常重复提醒（分钟）' }), { target: { value: '3' } })
  fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible()
  const body = request.mock.calls[1][2]
  expect(body).toMatchObject({ client_command_id: expect.any(String), expected_version: 0, notification_policy: { mode: 'ALL_AUTHORIZED', recipient_user_ids: [], repeat_seconds: 180 }, rules: [{ metric_code: 41206, lower: '2.5', upper: null, stale_after_seconds: 180 }] })
})
it('查看权限不产生保存入口，规则字段不能修改', async () => {
  const request = vi.fn().mockResolvedValue(initial)
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure={false} />)
  await choose(); expect(screen.getByRole('button', { name: '添加指标规则' })).toBeDisabled()
  expect(screen.getByRole('checkbox', { name: '通知所有有权查看本塘预警的人' })).toBeDisabled()
  expect(screen.queryByRole('button', { name: '保存本塘预警规则' })).not.toBeInTheDocument()
})
it('不确定写入锁定输入，同一命令原样重试，空白重复间隔保留null', async () => {
  const request = vi.fn().mockResolvedValueOnce(initial).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断')).mockResolvedValueOnce({ ...initial, version: 1 })
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试规则保存' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible()
  expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
  expect(request.mock.calls[1][2].notification_policy.repeat_seconds).toBeNull()
})
it('规则版本冲突禁止覆盖，允许重读；切公司迟到响应不回显', async () => {
  const request = vi.fn().mockResolvedValueOnce(initial).mockRejectedValueOnce(new FarmRequestError('VERSION_CONFLICT', '版本冲突'))
  const view = render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByText('规则已被他人修改，请重新读取后核对。')).toBeVisible()
  expect(screen.getByRole('button', { name: '保存本塘预警规则' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '重新读取规则' })).toBeEnabled()
  view.unmount()
  let finish!: (value: PondAlertSettings) => void
  const late = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ ...initial, metric_options: [{ code: 9, label: '新公司水温', unit: '℃' }] }), client = clientFor(late)
  const next = render(<PondAlertRules client={client} company="company-a" units={units} canConfigure />)
  fireEvent.change(screen.getByRole('combobox', { name: '规则塘口' }), { target: { value: 'pond-a' } })
  next.rerender(<PondAlertRules client={client} company="company-b" units={units} canConfigure />)
  await act(async () => finish(initial))
  await screen.findByRole('button', { name: '添加指标规则' })
  fireEvent.click(screen.getByRole('button', { name: '添加指标规则' }))
  expect(screen.getByRole('option', { name: '新公司水温（℃）' })).toBeVisible()
  expect(screen.queryByRole('option', { name: '溶氧（mg/L）' })).not.toBeInTheDocument()
})
it.each(['version', 'policy', 'rules'])('200保存回执%s不符时不宣告成功，保留原命令重试', async problem => {
  const wrong = { ...initial, version: problem === 'version' ? 2 : 1, ...(problem === 'policy' ? { notification_policy: { ...initial.notification_policy, mode: 'ALL_AUTHORIZED' } } : {}), ...(problem === 'rules' ? { rules: [{ rule_id: 'wrong', metric_code: 41206, enabled: true, lower: '9', upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING', sustain_seconds: 0, recovery_seconds: 0, stale_after_seconds: 60 }] } : {}) }
  const request = vi.fn().mockResolvedValueOnce(initial).mockResolvedValueOnce(wrong).mockResolvedValueOnce({ ...initial, version: 1 })
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByRole('button', { name: '用原操作重试规则保存' })).toBeVisible()
  expect(screen.queryByText('本塘预警规则已保存')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试规则保存' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible(); expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})
it('保存403清空旧规则与原命令，停止可编辑状态', async () => {
  const request = vi.fn().mockResolvedValueOnce(initial).mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '当前权限已取消', 403))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('操作权限')
  expect(screen.queryByRole('button', { name: '保存本塘预警规则' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '添加指标规则' })).not.toBeInTheDocument()
  expect(screen.getByRole('combobox', { name: '规则塘口' })).toBeDisabled()
})
it('权限失效后迟到的保存响应不得重新显示规则或成功提示', async () => {
  let finish!: (value: PondAlertSettings) => void
  const request = vi.fn().mockResolvedValueOnce(initial).mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  await choose(); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  await act(async () => window.dispatchEvent(new Event('huahai-permissions-changed')))
  await act(async () => finish({ ...initial, version: 1 }))
  expect(screen.queryByText('本塘预警规则已保存')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '添加指标规则' })).not.toBeInTheDocument()
})

const speciesSettings: PondAlertSettings = {
  ...initial,
  rules: [{ rule_id: 'composed', metric_code: 41206, enabled: true, lower: '5', upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING', sustain_seconds: 10, recovery_seconds: 30, stale_after_seconds: 180 }],
  base_rules: [{ rule_id: 'manual', metric_code: 41206, enabled: true, lower: null, upper: null, recovery_lower: null, recovery_upper: null, severity: 'WARNING', sustain_seconds: 10, recovery_seconds: 30, stale_after_seconds: 180 }],
  protection_summary: { state: 'COMPLETE', missing: [], conflicts: [], effective_ranges: [{ metric_code: 41206, label: '溶氧', unit: 'mg/L', lower: '5', upper: null, state: 'COMPLETE', lower_basis: [{ species_name: '草鱼', stage_name: '鱼苗', standard_id: 'stage' }], upper_basis: [] }] },
}
it('鱼种保护值与人工加严分开展示编辑，只允许调严并按base_rules核对回执', async () => {
  const request = vi.fn().mockResolvedValueOnce(speciesSettings).mockImplementationOnce(async (_path, _method, body) => ({ ...speciesSettings, version: 1, base_rules: body.rules.map((rule: { lower: string | null }) => ({ ...rule, lower: rule.lower === '6.0' ? '6' : rule.lower })) }))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  expect(screen.getByRole('cell', { name: '不低于 5' })).toBeVisible(); expect(screen.getByRole('cell', { name: '草鱼 / 鱼苗' })).toBeVisible()
  const lower = screen.getByRole('spinbutton', { name: '规则1异常下限' }); expect(lower).toHaveValue(null)
  fireEvent.change(lower, { target: { value: '4' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('单塘只能调严'); expect(request).toHaveBeenCalledTimes(1)
  fireEvent.change(lower, { target: { value: '6.0' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible(); expect(request.mock.calls[1][2].rules[0]).toMatchObject({ rule_id: 'manual', lower: '6.0' })
})
it('人工上下限留空沿用保护边界，恢复线仍可设置，不把合成规则写回人工设置', async () => {
  const request = vi.fn().mockResolvedValueOnce(speciesSettings).mockImplementationOnce(async (_path, _method, body) => ({ ...speciesSettings, version: 1, base_rules: body.rules }))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1恢复下限' }), { target: { value: '5.5' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible(); expect(request.mock.calls[1][2].rules[0]).toMatchObject({ lower: null, recovery_lower: '5.5' })
})
it('标准冲突保持醒目，保存回执的保护摘要损坏时原样重试', async () => {
  const current = { ...speciesSettings, protection_summary: { ...speciesSettings.protection_summary!, state: 'CONFLICT' as const } }
  const request = vi.fn().mockResolvedValueOnce(current).mockResolvedValueOnce({ ...current, version: 1, protection_summary: null })
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  expect(screen.getByText('混养标准冲突，继续按已明确的边界预警。')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' })); expect(await screen.findByRole('button', { name: '用原操作重试规则保存' })).toBeVisible(); expect(screen.queryByText('本塘预警规则已保存')).not.toBeInTheDocument()
})
it('恢复线不能越过继承的对侧边界', async () => {
  const response = { ...speciesSettings, protection_summary: { ...speciesSettings.protection_summary!, effective_ranges: [{ ...speciesSettings.protection_summary!.effective_ranges[0], upper: '10' }] } }
  const request = vi.fn().mockResolvedValue(response)
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1恢复下限' }), { target: { value: '11' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('恢复下限不得大于恢复上限'); expect(request).toHaveBeenCalledTimes(1)
})
it('公司收紧后只改重复提醒可保留旧人工阈值与恢复线，显式填更松新值仍拒绝', async () => {
  const response = { ...speciesSettings, base_rules: [{ ...speciesSettings.base_rules![0], lower: '4.0', recovery_lower: '4.5' }] }
  const request = vi.fn().mockResolvedValueOnce(response).mockImplementationOnce(async (_path, _method, body) => ({ ...response, version: 1, base_rules: body.rules, notification_policy: body.notification_policy }))
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1异常下限' }), { target: { value: '4.1' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' })); expect(await screen.findByRole('alert')).toHaveTextContent('单塘只能调严')
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1异常下限' }), { target: { value: '4' } }); fireEvent.change(screen.getByRole('spinbutton', { name: '持续异常重复提醒（分钟）' }), { target: { value: '2' } }); fireEvent.click(screen.getByRole('button', { name: '保存本塘预警规则' }))
  expect(await screen.findByText('本塘预警规则已保存')).toBeVisible(); expect(request.mock.calls[1][2]).toMatchObject({ rules: [{ lower: '4', recovery_lower: '4.5' }], notification_policy: { repeat_seconds: 120 } })
})
it('正式规则允许冲突拆成48方向，人工规则仍最多24条', async () => {
  const base = Array.from({ length: 24 }, (_, index) => ({ ...speciesSettings.base_rules![0], rule_id: 'manual-' + index }))
  const formal = Array.from({ length: 48 }, (_, index) => ({ ...speciesSettings.rules[0], rule_id: 'formal-' + index, ...(index % 2 ? { lower: null, upper: '4' } : {}) }))
  const request = vi.fn().mockResolvedValue({ ...speciesSettings, base_rules: base, rules: formal })
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  expect(within(screen.getByRole('table', { name: '当前执行界限' })).getAllByRole('row')).toHaveLength(49); expect(screen.getAllByRole('button', { name: '移除规则' })).toHaveLength(24)
})
it('鱼种保护范围、加严草稿和已保存执行界限明确分开', async () => {
  const response = { ...speciesSettings, rules: [{ ...speciesSettings.rules[0], lower: '9' }], base_rules: [{ ...speciesSettings.base_rules![0], lower: '9' }] }
  const request = vi.fn().mockResolvedValue(response)
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />); await choose()
  expect(screen.getByRole('columnheader', { name: '鱼种保护范围' })).toBeVisible(); expect(screen.getByRole('cell', { name: '不低于 5' })).toBeVisible(); expect(screen.getByRole('cell', { name: '低于 9' })).toBeVisible()
  fireEvent.change(screen.getByRole('spinbutton', { name: '规则1异常下限' }), { target: { value: '10' } }); expect(screen.getByRole('cell', { name: '低于 9' })).toBeVisible(); expect(screen.queryByRole('cell', { name: '低于 10' })).not.toBeInTheDocument()
})
it.each([401, 403])('规则GET%s闭锁，后续公司标准事件不得重开或发出新请求', async status => {
  const request = vi.fn().mockRejectedValueOnce(new FarmRequestError('SCOPE_FORBIDDEN', '权限已取消', status)).mockResolvedValue(speciesSettings)
  render(<PondAlertRules client={clientFor(request)} company="company-a" units={units} canConfigure />)
  fireEvent.change(screen.getByRole('combobox', { name: '规则塘口' }), { target: { value: 'pond-a' } }); expect(await screen.findByRole('alert')).toBeVisible()
  await act(async () => announceSpeciesAlertChange({ company: 'company-a', kind: 'STANDARDS', source: 'later-update' }))
  expect(request).toHaveBeenCalledTimes(1); expect(screen.getByRole('combobox', { name: '规则塘口' })).toBeDisabled(); expect(screen.queryByRole('table', { name: '当前执行界限' })).not.toBeInTheDocument(); expect(screen.queryByRole('button', { name: '保存本塘预警规则' })).not.toBeInTheDocument()
})
