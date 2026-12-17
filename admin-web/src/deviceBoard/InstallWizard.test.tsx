// 安装新盒子向导：步骤导航、各步门槛、错误与不支持串口的提示。
// 串口与接口逻辑由 useGatewayOnboarding 提供（另有 GatewayOnboardingWorkspace 的完整测试），这里用可控的替身驱动界面。
import { readFileSync } from 'node:fs'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactNode } from 'react'
import InstallWizard, { classicOnboardingHref } from './InstallWizard'
import { adminApi } from '../api'
import { resetCompanyNames, topbarContextName, useCompanyNames } from '../companyContext'
import { useSelectedCompanyId } from '../companySelection'
import type { AuthenticatedUser } from '../types'
import { ED1, ED2 } from '../test/boxModelFixtures'

const { stations, flowState, flowActions } = vi.hoisted(() => ({
  stations: vi.fn(),
  flowState: { current: {} as Record<string, unknown> },
  flowActions: { createSession: vi.fn(), connect: vi.fn(), install: vi.fn(), stop: vi.fn(), cancel: vi.fn(), selectSession: vi.fn(), refresh: vi.fn(), setBundleId: vi.fn(), setConfirmed: vi.fn(), setName: vi.fn(), setPosition: vi.fn(), setSn: vi.fn(), changeWifi: vi.fn() },
}))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read: vi.fn(), mutate: vi.fn() } }))
vi.mock('../api/http', () => ({ readOnboardingStations: stations }))
// 塘口范围：给一个可选塘口的简单替身（真实组件另有测试）
vi.mock('../AdminPondContext', async () => {
  const { useState } = await import('react')
  return {
    AdminPondScope: ({ children, leading }: { children: (v: unknown) => ReactNode; leading?: ReactNode }) => {
      const [unit, setUnit] = useState('')
      const value = { unit: unit ? { unit_id: unit, name: '3号塘', code: null, status: 'ACTIVE' } : null, canWrite: true, gateways: [{ id: 'gw-1', lastSeen: '11-20 08:05', status: '正常' }], gatewaysLoading: false, scopeKey: 'k:' + unit, refresh: vi.fn() }
      return <><section className="station-scope">{leading}<label>塘口<select aria-label="塘口" value={unit} onChange={e => setUnit(e.target.value)}><option value="">请选择</option><option value="u1">3号塘</option></select></label></section>{children(value)}</>
    },
  }
})
vi.mock('../GatewayOnboardingWorkspace', () => ({
  onboardingFinal: new Set(['READY', 'CANCELLED', 'EXPIRED']),
  onboardingLabels: { DRAFT: '等待连接盒子', DETECTED: '设备检测通过', WAITING_DEVICE: '等待盒子上线', READY: '网关已就绪', CANCELLED: '已取消' },
  useGatewayOnboarding: () => ({ ...flowState.current, ...flowActions }),
}))

const user = { userId: 'u-1', displayName: '安装员', roles: ['STATION_OPERATOR'] } as unknown as AuthenticatedUser
const baseFlow = {
  session: null, sessions: [], probe: null, busy: false, loading: false, error: '', readError: '', bundleError: '', recovery: { pending: null, error: '' }, storageWarning: '',
  name: '', position: '', sn: '',
  model: ED1, wifi: { ssid: '', password: '' }, wifiError: '',
  bundles: [{ ...ED1, bundle_id: 'b1', version: '1.2.0' }], bundleId: '', confirmed: false, progress: '', canOperate: true, enabled: true, serialSupported: true, canAddSensors: true, sensorHref: '/sensor-onboarding?x=1',
}
const session = (phase: string) => ({ id: 's1', gateway_id: 'gw-1', name: '1号塘设备柜', install_position: '塘边', phase, version: 2, error_code: null })
const probe = { hardware: 'ED1-V2', vendor_firmware: '2.1.6', uid: 'abcdef123456', free_bytes: 204800, existing_identity: false }
const flow = (over: Record<string, unknown> = {}) => { flowState.current = { ...baseFlow, ...over } }

beforeEach(() => {
  window.history.replaceState(null, '', '/?workspace=devices&install=1')
  stations.mockReset().mockResolvedValue([
    { station_id: 'st-1', station_code: 'S1', name: '示例基地', organization_id: 'org-1', status: 'ACTIVE' },
    { station_id: 'st-2', station_code: 'S2', name: '河口站', organization_id: 'org-2', status: 'ACTIVE' },
  ])
  Object.values(flowActions).forEach(fn => fn.mockReset())
  flow()
})

const stepOf = () => screen.getByRole('list', { name: '安装步骤' }).querySelector('[aria-current="step"]')?.textContent

async function pickPond() {
  render(<InstallWizard user={user} onExit={vi.fn()} />)
  fireEvent.change(await screen.findByLabelText(/^公司/), { target: { value: 'org-1' } })
  fireEvent.change(screen.getByLabelText(/^基地/), { target: { value: 'st-1' } })
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
}

it('第 1 步：没选塘口不能下一步；选好公司/基地/塘口后进入“连接盒子”，范围条只读', async () => {
  render(<InstallWizard user={user} onExit={vi.fn()} />)
  expect(stepOf()).toContain('选择塘口')
  fireEvent.change(await screen.findByLabelText(/^公司/), { target: { value: 'org-1' } })
  // 只列这家公司的基地
  const baseSelect = screen.getByLabelText(/^基地/)
  expect(within(baseSelect).queryByRole('option', { name: /河口站/ })).not.toBeInTheDocument()
  fireEvent.change(baseSelect, { target: { value: 'st-1' } })
  const next = await screen.findByRole('button', { name: '下一步：连接盒子' })
  expect(next).toBeDisabled()
  fireEvent.change(screen.getByLabelText('塘口'), { target: { value: 'u1' } })
  expect(screen.getByText('装在：示例基地 · 3号塘')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  await waitFor(() => expect(stepOf()).toContain('连接盒子'))
  expect(screen.getByRole('region', { name: '加盒子' })).toHaveClass('install-wizard--locked')
  expect(screen.getByLabelText(/^基地/)).toBeDisabled()
})

it('第 2 步：盒子名称必填；填好后创建登记，“上一步”回到选塘口', async () => {
  await pickPond()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一步：连接盒子' }))
  expect(await screen.findByText('请给盒子起个名字，例如“1号塘设备柜”')).toBeInTheDocument()
  expect(flowActions.createSession).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText(/^盒子名称/), { target: { value: '1号塘设备柜' } })
  expect(flowActions.setName).toHaveBeenCalledWith('1号塘设备柜')
  fireEvent.click(screen.getByRole('button', { name: '上一步' }))
  await waitFor(() => expect(stepOf()).toContain('选择塘口'))
})

it('第 2 步：已有登记时点“连接盒子”打开串口；浏览器不支持串口时说清楚并禁用按钮', async () => {
  flow({ session: session('DRAFT') })
  await pickPond()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  const connect = await screen.findByRole('button', { name: '连接盒子' })
  fireEvent.click(connect)
  expect(flowActions.connect).toHaveBeenCalledTimes(1)
  cleanupAndRender({ session: session('DRAFT'), serialSupported: false })
  await pickPondAgain()
  expect(await screen.findByText('这个浏览器不能连接盒子')).toBeInTheDocument()
  expect(screen.getByText(/Web Serial/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '连接盒子' })).toBeDisabled()
})

it('第 3 步检测结果 → 第 4 步确认绑定：要选版本并勾选确认才能安装；出错时显示原因', async () => {
  flow({ session: session('DETECTED'), probe })
  await pickPond()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  await waitFor(() => expect(stepOf()).toContain('自动检测'))
  expect(screen.getByText('ED1 V2（4G，485 × 1）')).toBeInTheDocument()
  expect(screen.getByText('abcdef123456')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '下一步：确认绑定' }))
  await waitFor(() => expect(stepOf()).toContain('确认绑定'))
  expect(screen.getByText('示例基地', { selector: 'dd' })).toBeInTheDocument()
  const install = screen.getByRole('button', { name: '安装并绑定' })
  expect(install).toBeDisabled()
  // 勾选确认（替身 setConfirmed 被调用），状态由 hook 回传
  fireEvent.click(screen.getByLabelText(/我已核对盒子、基地和塘口/))
  expect(flowActions.setConfirmed).toHaveBeenCalledWith(true)
  cleanupAndRender({ session: session('DETECTED'), probe, confirmed: true, bundleId: '', error: '当前首版仅支持已核验的 ED1 V2、固件 2.1.6。' })
  await pickPondAgain()
  fireEvent.click(await screen.findByRole('button', { name: '下一步：确认绑定' }))
  expect(screen.getByRole('button', { name: '安装并绑定' })).toBeDisabled() // 还没选版本
  expect(screen.getByRole('alert')).toHaveTextContent('当前首版仅支持已核验的 ED1 V2')
  cleanupAndRender({ session: session('DETECTED'), probe, confirmed: true, bundleId: 'b1' })
  await pickPondAgain()
  fireEvent.click(await screen.findByRole('button', { name: '下一步：确认绑定' }))
  fireEvent.click(screen.getByRole('button', { name: '安装并绑定' }))
  expect(flowActions.install).toHaveBeenCalledTimes(1)
  // 上一步回到检测结果
  fireEvent.click(screen.getByRole('button', { name: '上一步' }))
  await waitFor(() => expect(stepOf()).toContain('自动检测'))
})

it('第 5 步：等待上线 / 已上线，显示是否已开始上报，可刷新；完成回到设备中心', async () => {
  const onExit = vi.fn()
  flow({ session: session('READY') })
  render(<InstallWizard user={user} onExit={onExit} />)
  fireEvent.change(await screen.findByLabelText(/^公司/), { target: { value: 'org-1' } })
  fireEvent.change(screen.getByLabelText(/^基地/), { target: { value: 'st-1' } })
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  await waitFor(() => expect(stepOf()).toContain('完成'))
  expect(screen.getByText('盒子已上线，安装完成')).toBeInTheDocument()
  expect(screen.getByText('已开始上报，最近一次 11-20 08:05')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(flowActions.refresh).toHaveBeenCalled()
  expect(screen.getByRole('link', { name: '添加探头' })).toHaveAttribute('href', '/sensor-onboarding?x=1')
  fireEvent.click(screen.getByRole('button', { name: '完成' }))
  expect(onExit).toHaveBeenCalled()
})

it('读不到基地时显示错误并可重试；技术接入页面链接带上 classic=1 与所选基地', async () => {
  stations.mockRejectedValueOnce(new Error('down'))
  render(<InstallWizard user={user} />)
  expect(await screen.findByText('授权基地暂时没有读取成功，请稍后重试。')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /重试|重新/ }))
  expect(await screen.findByLabelText(/^公司/)).toBeInTheDocument()
  expect(screen.getByRole('link', { name: '使用技术接入页面' })).toHaveAttribute('href', '/gateway-onboarding?classic=1')
  expect(classicOnboardingHref('st-1', 'u1')).toBe('/gateway-onboarding?classic=1&station_id=st-1&unit_id=u1')
})

// ———— 小工具：同一用例里换一种 hook 状态重新渲染
import { cleanup } from '@testing-library/react'
function cleanupAndRender(over: Record<string, unknown>) { cleanup(); flow(over) }
async function pickPondAgain() { await pickPond(); fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' })) }

it('上次登记结果待确认：显示当时填写的内容并锁定，“确认上次创建”按原值核对上次结果', async () => {
  flow({ name: '1号塘设备柜', position: '塘边', sn: 'SN-9', recovery: { pending: { key: 'k', body: {} }, error: '' } })
  await pickPond()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  expect(await screen.findByText(/上次登记的结果还没确认/)).toBeInTheDocument()
  expect(screen.getByLabelText(/^盒子名称/)).toHaveValue('1号塘设备柜')
  expect(screen.getByLabelText(/^盒子名称/)).toBeDisabled()
  expect(screen.getByLabelText(/^安装位置/)).toBeDisabled()
  expect(screen.getByLabelText(/^机身序列号/)).toHaveValue('SN-9')
  fireEvent.click(screen.getByRole('button', { name: '确认上次创建' }))
  expect(flowActions.createSession).toHaveBeenCalledWith({ name: '1号塘设备柜', position: '塘边', serial: 'SN-9' })
  expect(screen.queryByText('请给盒子起个名字，例如“1号塘设备柜”')).not.toBeInTheDocument()
})

it('正常登记：填好的名称（hook 状态）原样提交', async () => {
  flow({ name: '2号塘设备柜' })
  await pickPond()
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  fireEvent.click(await screen.findByRole('button', { name: '下一步：连接盒子' }))
  expect(flowActions.createSession).toHaveBeenCalledWith({ name: '2号塘设备柜', position: '', serial: '' })
})

it('加盒子完成页：“接着给这个盒子加探头”是可选入口（带上基地/塘/盒子），“完成”照常可用', async () => {
  const onExit = vi.fn(), onBoxReady = vi.fn()
  flow({ session: session('READY') })
  render(<InstallWizard user={user} onExit={onExit} onBoxReady={onBoxReady} />)
  fireEvent.change(await screen.findByLabelText(/^公司/), { target: { value: 'org-1' } })
  fireEvent.change(screen.getByLabelText(/^基地/), { target: { value: 'st-1' } })
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  await waitFor(() => expect(stepOf()).toContain('完成'))
  const next = screen.getByRole('button', { name: '接着给这个盒子加探头' })
  expect(next).not.toHaveClass('ds-btn--primary')
  expect(screen.getByRole('button', { name: '完成' })).toHaveClass('ds-btn--primary')
  fireEvent.click(next)
  expect(onBoxReady).toHaveBeenCalledWith(expect.objectContaining({ unitId: 'u1', gatewayId: 'gw-1', gatewayName: '1号塘设备柜', base: expect.objectContaining({ id: 'st-1' }) }))
  expect(onExit).not.toHaveBeenCalled()
})

it('先按权限定范围：平台管理员先选公司（只有一家也先显示公司）再选基地；公司账号只有自己公司时直接选基地', async () => {
  stations.mockResolvedValue([{ station_id: 'st-1', station_code: 'S1', name: '示例基地', organization_id: 'org-1', status: 'ACTIVE' }, { station_id: 'st-3', station_code: 'S3', name: '东区基地', organization_id: 'org-1', status: 'ACTIVE' }])
  const admin = { ...user, roles: ['PLATFORM_SUPER_ADMIN'] } as unknown as AuthenticatedUser
  const first = render(<InstallWizard user={admin} onExit={vi.fn()} />)
  expect(await screen.findByLabelText(/^公司/)).toHaveValue('org-1')
  expect(screen.getByLabelText(/^基地/)).toBeEnabled()
  first.unmount()
  stations.mockResolvedValue([{ station_id: 'st-1', station_code: 'S1', name: '示例基地', organization_id: 'org-1', status: 'ACTIVE' }, { station_id: 'st-2', station_code: 'S2', name: '河口站', organization_id: 'org-2', status: 'ACTIVE' }])
  // 选定的公司会写进地址栏（顶栏跟着显示）；这里换一个没有公司的地址看“先选公司”
  window.history.replaceState(null, '', '/?workspace=add-box')
  const second = render(<InstallWizard user={admin} onExit={vi.fn()} />)
  const company = await screen.findByLabelText(/^公司/)
  expect(company).toHaveValue('')
  // 没选公司时基地不可选，提示先选公司
  expect(screen.getByLabelText(/^基地/)).toBeDisabled()
  expect(screen.getByText('先选公司，再选基地和塘口。')).toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-2' } })
  expect(within(screen.getByLabelText(/^基地/)).getByRole('option', { name: '河口站' })).toBeInTheDocument()
  second.unmount()
  stations.mockResolvedValue([{ station_id: 'st-1', station_code: 'S1', name: '示例基地', organization_id: 'org-1', status: 'ACTIVE' }, { station_id: 'st-3', station_code: 'S3', name: '东区基地', organization_id: 'org-1', status: 'ACTIVE' }])
  render(<InstallWizard user={user} onExit={vi.fn()} />)
  await screen.findByLabelText(/^基地/)
  expect(screen.queryByLabelText(/^公司/)).not.toBeInTheDocument()
  expect(screen.getByText('先选基地，再选塘口。')).toBeInTheDocument()
})

it('公司按当前上下文预填（地址栏 company_id / 设备中心的公司），平台管理员仍可改；选好基地后公司/基地/塘口这一行仍左对齐占满宽度', async () => {
  window.history.replaceState(null, '', '/?workspace=add-box&company_id=org-2')
  const admin = { ...user, roles: ['PLATFORM_SUPER_ADMIN'] } as unknown as AuthenticatedUser
  const first = render(<InstallWizard user={admin} onExit={vi.fn()} />)
  const company = await screen.findByLabelText(/^公司/)
  await waitFor(() => expect(company).toHaveValue('org-2'))
  expect(within(screen.getByLabelText(/^基地/)).getByRole('option', { name: '河口站' })).toBeInTheDocument()
  fireEvent.change(company, { target: { value: 'org-1' } })
  expect(company).toHaveValue('org-1')
  first.unmount()
  window.history.replaceState(null, '', '/?workspace=devices')
  render(<InstallWizard user={admin} companyId="org-1" onExit={vi.fn()} />)
  await waitFor(() => expect(screen.getByLabelText(/^公司/)).toHaveValue('org-1'))
  const css = readFileSync('src/deviceBoard/install-wizard.css', 'utf8')
  expect(css).toMatch(/\.install-guide \.station-scope, \.install-wizard \.station-scope \{ width: 100%; max-width: none; margin-inline: 0; justify-self: stretch; \}/)
})

function DirectTopbar({ page }: { page: 'add-box' | 'add-probe' }) {
  const names = useCompanyNames()
  const company = useSelectedCompanyId()
  return <output aria-label="顶栏公司">{topbarContextName({ page, platformAdmin: true, companyId: company, names })}</output>
}

it('直接打开加盒子（平台管理员，地址栏带 company_id，缓存里还没有公司名）：补读公司名，公司下拉和顶栏显示名称，不显示编号片段；地址栏没有基地时去掉残留的 unit_id', async () => {
  resetCompanyNames()
  vi.mocked(adminApi.read).mockReset().mockImplementation(async (path: string) => {
    if (path === '/organizations/org-1') return { organization_id: 'org-1', name: '示例养殖合作社' }
    if (path === '/organizations/org-2') throw new Error('forbidden')
    return {}
  })
  window.history.replaceState(null, '', '/?workspace=add-box&company_id=org-1&unit_id=u-bad')
  const admin = { ...user, roles: ['PLATFORM_SUPER_ADMIN'] } as unknown as AuthenticatedUser
  render(<><DirectTopbar page="add-box" /><InstallWizard user={admin} onExit={vi.fn()} /></>)
  const company = await screen.findByLabelText(/^公司/)
  await waitFor(() => expect(within(company).getByRole('option', { name: '示例养殖合作社' })).toBeInTheDocument())
  await waitFor(() => expect(within(company).getByRole('option', { name: '公司名暂未读取（第 2 家）' })).toBeInTheDocument())
  expect(document.body.textContent).not.toMatch(/公司（org-/)
  expect(screen.getByRole('status', { name: '顶栏公司' })).toHaveTextContent('示例养殖合作社')
  expect(new URLSearchParams(window.location.search).get('unit_id')).toBeNull()
  expect(new URLSearchParams(window.location.search).get('company_id')).toBe('org-1')
})

it('第 2 步选串口：点“连接盒子”之前说明盒子在列表里叫什么；取消或没选到时给排查清单（代替报错），“重新选择”再打开选择窗口', async () => {
  flow({ session: session('DRAFT') })
  const view = render(<InstallWizard user={user} onExit={vi.fn()} />)
  fireEvent.change(await screen.findByLabelText(/^公司/), { target: { value: 'org-1' } })
  fireEvent.change(screen.getByLabelText(/^基地/), { target: { value: 'st-1' } })
  fireEvent.change(await screen.findByLabelText('塘口'), { target: { value: 'u1' } })
  fireEvent.click(screen.getByRole('button', { name: '下一步：连接盒子' }))
  await screen.findByRole('button', { name: '连接盒子' })
  expect(screen.getByText('弹出的列表里，盒子在 Mac 上一般显示为 cu.usbserial-…，在 Windows 上是名称里带 USB 的 COM 口。看不到这一项就先取消。')).toBeInTheDocument()
  expect(screen.queryByRole('group', { name: '没有选到盒子的串口' })).not.toBeInTheDocument()
  // 取消了选择窗口
  flow({ session: session('DRAFT'), portMissing: true, error: '未选择盒子串口，检测尚未开始。请重新连接并选择串口。' })
  view.rerender(<InstallWizard user={user} onExit={vi.fn()} />)
  const help = await screen.findByRole('group', { name: '没有选到盒子的串口' })
  const list = within(help).getByRole('list', { name: '串口排查清单' })
  for (const item of ['能传数据的 Type-C 线', '转接头或扩展坞', '换一个 USB 口', 'Thonny', '系统信息 → USB']) expect(list).toHaveTextContent(item)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  fireEvent.click(within(help).getByRole('button', { name: '重新选择' }))
  expect(flowActions.connect).toHaveBeenCalledTimes(1)
  // 不点名具体芯片
  expect(document.body.textContent).not.toMatch(/CH340|CP210/)
})

it('ED2：确认这一步填 WiFi，密码默认遮住、可以点开看；不提 SIM 卡。ED1 没有这两个框', async () => {
  const two = { model: ED2, probe: { ...probe, hardware: 'ED2-V1', vendor_firmware: '0.1.1' }, bundles: [{ ...ED2, bundle_id: 'b2', version: '2.0.0' }], session: session('DETECTED') }
  flow({ ...two, wifi: { ssid: '果园', password: 'synthetic-only' }, wifiError: 'WiFi 密码不对' })
  await pickPondAgain()
  expect(screen.getByText('ED2 V1（WiFi，485 × 2）')).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: '下一步：确认绑定' }))
  const password = screen.getByLabelText(/^WiFi 密码/)
  expect(password).toHaveClass('wifi-fields__masked')
  fireEvent.click(screen.getByRole('button', { name: '显示密码' }))
  expect(password).not.toHaveClass('wifi-fields__masked')
  fireEvent.change(password, { target: { value: 'another-one' } })
  expect(flowActions.changeWifi).toHaveBeenCalledWith({ ssid: '果园', password: 'another-one' })
  expect(screen.getByRole('alert')).toHaveTextContent('WiFi 密码不对')
  expect(screen.getByRole('option', { name: '2.0.0 · ED2 V1（WiFi，485 × 2）' })).toBeInTheDocument()
  expect(document.body.textContent).not.toMatch(/SIM|天线/)
  cleanupAndRender({ session: session('DETECTED'), probe })
  await pickPondAgain()
  expect(screen.getByText(/SIM 卡和 4G 天线/)).toBeInTheDocument()
  fireEvent.click(await screen.findByRole('button', { name: '下一步：确认绑定' }))
  expect(screen.queryByLabelText(/^WiFi/)).not.toBeInTheDocument()
})

it('没装完的盒子重新连接：连接时留在第 2 步；真正在安装时留在第 4 步，能停止', async () => {
  for (const phase of ['PROVISIONING', 'INSTALL_READY', 'INSTALLING']) {
    cleanupAndRender({ session: session(phase), busy: true, action: 'connect' })
    await pickPondAgain()
    expect(stepOf()).toContain('连接盒子')
    expect(screen.getByRole('button', { name: '正在连接…' })).toBeDisabled()
    cleanupAndRender({ session: session(phase), busy: true, action: 'install', progress: '正在安装程序 1/5' })
    await pickPondAgain()
    expect(stepOf()).toContain('确认绑定')
    expect(screen.getByText('正在安装程序 1/5')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '停止安装' })).toBeEnabled()
  }
})
