import { act, fireEvent, render, screen } from '@testing-library/react'
import PondAlertRules from './PondAlertRules'
import { FarmRequestError, type FarmClient } from './api/farm'
import type { PondAlertSettings } from './pondAlertTypes'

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
