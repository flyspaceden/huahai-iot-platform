import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmOverviewSettings from './FarmOverviewSettings'
import { FarmRequestError, type FarmClient } from './api/farm'

const settings = { version: 0, metric_codes: [41206, 41201, 41202, 41207], metric_options: [{ code: 41206, label: '溶氧', unit: 'mg/L' }, { code: 41201, label: '水温', unit: '℃' }, { code: 41202, label: 'pH', unit: '' }, { code: 41207, label: '氨氮', unit: 'mg/L' }, { code: 41204, label: '电导率', unit: 'µS/cm' }] }
const clientFor = (request: ReturnType<typeof vi.fn>) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient

it('空保存回执锁定原操作重试，不允许另起配置命令', async () => {
  const request = vi.fn().mockResolvedValueOnce(settings).mockResolvedValueOnce(null).mockResolvedValueOnce({ ...settings, version: 1 })
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure />)
  await screen.findByRole('checkbox', { name: '溶氧（mg/L）' })
  fireEvent.click(screen.getByRole('button', { name: '保存首页重点指标' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试指标保存' })
  expect(screen.getByRole('checkbox', { name: '水温（℃）' })).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('首页重点指标已保存。')).toBeVisible()
  expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})

it('从正式目录读取默认指标，以独立版本保存选择与展示顺序', async () => {
  const request = vi.fn().mockResolvedValueOnce(settings).mockResolvedValueOnce({ ...settings, version: 1, metric_codes: [41201, 41206, 41202, 41207, 41204] })
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '电导率（µS/cm）' }))
  fireEvent.click(screen.getByRole('button', { name: '上移水温' }))
  fireEvent.click(screen.getByRole('button', { name: '保存首页重点指标' }))
  expect(await screen.findByText('首页重点指标已保存。')).toBeVisible()
  expect(request.mock.calls[1]).toEqual(['/organizations/A/overview-settings', 'PUT', { client_command_id: expect.any(String), expected_version: 0, metric_codes: [41201, 41206, 41202, 41207, 41204] }])
})
it('只读账号可看设置，无保存入口，不能改选项', async () => {
  const request = vi.fn().mockResolvedValue(settings)
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure={false} />)
  expect(await screen.findByRole('checkbox', { name: '溶氧（mg/L）' })).toBeChecked()
  expect(screen.getByRole('checkbox', { name: '电导率（µS/cm）' })).toBeDisabled()
  expect(screen.queryByRole('button', { name: '保存首页重点指标' })).not.toBeInTheDocument()
  expect(request.mock.calls.every(call => call[1] === 'GET')).toBe(true)
})
it('至少保留一项，清空不发写入请求', async () => {
  const request = vi.fn().mockResolvedValue(settings)
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure />)
  await screen.findByRole('checkbox', { name: '溶氧（mg/L）' })
  screen.getAllByRole('checkbox').filter(element => (element as HTMLInputElement).checked).forEach(element => fireEvent.click(element))
  fireEvent.click(screen.getByRole('button', { name: '保存首页重点指标' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('请选择1至12项')
  expect(request).toHaveBeenCalledTimes(1)
})
it('网络结果不确定时锁定配置，以同一命令重试', async () => {
  const request = vi.fn().mockResolvedValueOnce(settings).mockRejectedValueOnce(new FarmRequestError('NETWORK_UNAVAILABLE', '网络中断')).mockResolvedValueOnce({ ...settings, version: 1 })
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure />)
  await screen.findByRole('checkbox', { name: '溶氧（mg/L）' })
  fireEvent.click(screen.getByRole('button', { name: '保存首页重点指标' }))
  const retry = await screen.findByRole('button', { name: '用原操作重试指标保存' })
  expect(screen.getByRole('checkbox', { name: '水温（℃）' })).toBeDisabled()
  fireEvent.click(retry)
  expect(await screen.findByText('首页重点指标已保存。')).toBeVisible()
  expect(request.mock.calls[1][2]).toEqual(request.mock.calls[2][2])
})
it('切换公司丢弃迟到的旧配置，只显示新公司指标', async () => {
  let finish!: (value: typeof settings) => void
  const request = vi.fn().mockImplementationOnce(() => new Promise(resolve => { finish = resolve })).mockResolvedValueOnce({ version: 2, metric_codes: [9], metric_options: [{ code: 9, label: '新公司指标', unit: '' }] }), client = clientFor(request)
  const page = render(<FarmOverviewSettings client={client} company="A" canConfigure />)
  page.rerender(<FarmOverviewSettings client={client} company="B" canConfigure />)
  expect(await screen.findByRole('checkbox', { name: '新公司指标' })).toBeChecked()
  await act(async () => finish(settings))
  expect(screen.queryByRole('checkbox', { name: '水温（℃）' })).not.toBeInTheDocument()
})
it('缺失指标目录不伪造默认项，重读恢复；版本冲突禁止覆盖', async () => {
  const request = vi.fn().mockResolvedValueOnce({ version: 0, metric_codes: [41206], metric_options: [] }).mockResolvedValueOnce(settings).mockRejectedValueOnce(new FarmRequestError('VERSION_CONFLICT', '版本冲突'))
  render(<FarmOverviewSettings client={clientFor(request)} company="A" canConfigure />)
  expect(await screen.findByRole('alert')).toHaveTextContent('未完整读取')
  expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '重新读取首页指标' }))
  await screen.findByRole('checkbox', { name: '溶氧（mg/L）' })
  fireEvent.click(screen.getByRole('button', { name: '保存首页重点指标' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '保存首页重点指标' })).toBeDisabled())
  expect(await screen.findByRole('alert')).toHaveTextContent('你的输入已保留')
})
