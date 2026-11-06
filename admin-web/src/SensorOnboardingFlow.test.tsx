import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { adminApi } from './api'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import { reminders, sensorFlowFixture } from './test/sensor-flow-fixture'
const original = { ...adminApi }
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); sessionStorage.clear() })
afterEach(() => { Object.assign(adminApi, original); vi.unstubAllGlobals() })

it('one task carries address 07 from trial through publish/install/refresh/ACK/current storage, with no repeated context or automatic writes', async () => {
  const f = sensorFlowFixture(); Object.assign(adminApi, f.api)
  const view = render(<SensorOnboardingWorkspace {...f.props} />)
  fireEvent.change(await screen.findByLabelText('安装测点'), { target: { value: 'qa-point' } })
  fireEvent.change(screen.getByLabelText('探头实际地址'), { target: { value: '7' } })
  const tools = screen.getByText('找不到型号？添加型号资料').closest('details')!
  tools.open = true
  fireEvent(tools, new Event('toggle'))
  fireEvent.click(await screen.findByRole('button', { name: '继续核对' }))
  fireEvent.change(await screen.findByLabelText('氨氮实物量程'), { target: { value: '100' } })
  for (const reminder of reminders) fireEvent.click(screen.getByLabelText(reminder))
  expect(screen.getByLabelText('尚未解决的问题（一行一项）')).toHaveValue('')
  expect(screen.queryByLabelText('采集盒子')).not.toBeInTheDocument()
  expect(screen.queryByLabelText('探头实际地址')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '只读试采一次' }))
  fireEvent.click(await screen.findByRole('button', { name: '核对后填入样例' }, { timeout: 5000 }))
  await screen.findByRole('button', { name: '已采用此样例，请保存草稿' })
  expect(f.log.find(c => c.path.endsWith('/diagnostic-reads'))?.body).toMatchObject({ address: 7, bus_id: 'rs485-1' })
  fireEvent.click(screen.getByRole('button', { name: '保存草稿' }))
  await waitFor(() => expect(screen.getByLabelText(/我已核对原文、地址/)).toBeEnabled())
  fireEvent.click(screen.getByLabelText(/我已核对原文、地址/))
  fireEvent.click(screen.getByRole('button', { name: '确认并发布模板' }))
  const save = await screen.findByRole('button', { name: '新增并下发' })
  expect(screen.getByLabelText('本次安装信息')).toHaveTextContent('地址 7')
  expect(screen.queryByLabelText('探头实际地址')).not.toBeInTheDocument()
  fireEvent.click(save)
  await screen.findByText(/等待设备确认：目标 12/)
  const count = f.log.filter(c => c.method !== 'GET').length
  view.unmount(); render(<SensorOnboardingWorkspace {...f.props} />)
  await screen.findByText(/等待设备确认：目标 12/)
  expect(f.log.filter(c => c.method !== 'GET')).toHaveLength(count)
  expect(screen.queryByRole('link', { name: '查看基地大屏' })).not.toBeInTheDocument()
  f.acknowledge(); f.store()
  await waitFor(() => expect(screen.getByRole('button', { name: '刷新状态' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  expect(await screen.findByRole('link', { name: '查看基地大屏' })).toHaveAttribute('href', '/screens/base/qa-station')
  expect(screen.getAllByText(/质量：存疑/)).toHaveLength(2)
}, 15000)
