import {renderPond as render,testPondQuery} from './test/pondScope'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import GatewayApplicationWorkspace from './GatewayApplicationWorkspace'
import type { Gateway, Station } from './types'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const station = { id: 's1', code: 'S1' } as Station
const gateway = { id: 'g1', name: '阳江盒子', stationCode: 'S1' } as Gateway
let state: Record<string, unknown>
beforeEach(() => {
  state = { deployment_version: 2, deployment_id: 'd1', status: 'HEALTHY', active_version: '1.0.0', previous_version: '0.9.0', desired_version: '1.0.0', capability_ready: true, local_health: 'HEALTHY', cloud_confirmation: false }
  read.mockReset().mockImplementation((path: string) => Promise.resolve(path === '/gateway-app-releases' ? [{ version: '1.1.0', target_hardware: 'ED1-V1' }] : state))
  mutate.mockReset().mockResolvedValue({ status: 'PENDING_RELEASE' })
})
async function open(roles = ['PLATFORM_SUPER_ADMIN']) {
  render(<GatewayApplicationWorkspace station={station} gateways={[gateway]} roles={roles} />)
  fireEvent.change(screen.getByLabelText('采集盒子'), { target: { value: 'g1' } })
  await screen.findByText('设备报告本地运行健康')
}
it('选择登记版本和核对后才提交，登记目标不冒充升级成功', async () => {
  await open()
  const button = screen.getByRole('button', { name: '升级采集程序' })
  expect(button).toBeDisabled()
  fireEvent.change(screen.getByLabelText('已登记程序版本'), { target: { value: '1.1.0' } })
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(button)
  await screen.findByText(/升级目标已登记，等待设备执行/)
  expect(mutate.mock.calls[0][2]).toEqual({ gateway_id: 'g1', release_version: '1.1.0', expected_version: 2 })
  expect(screen.getByText(/云端连接确认：尚未确认/)).toBeInTheDocument()
})
it('结果未知时保持同一个请求身份重试', async () => {
  await open()
  fireEvent.change(screen.getByLabelText('已登记程序版本'), { target: { value: '1.1.0' } })
  fireEvent.click(screen.getByRole('checkbox'))
  mutate.mockRejectedValueOnce(new Error('offline'))
  fireEvent.click(screen.getByRole('button', { name: '升级采集程序' }))
  await screen.findByRole('alert')
  const key = mutate.mock.calls[0][3]
  fireEvent.click(screen.getByRole('button', { name: '升级采集程序' }))
  await waitFor(() => expect(mutate.mock.calls).toHaveLength(2))
  expect(mutate.mock.calls[1][3]).toEqual(key)
})
it('查看者与未核验启动器的盒子不能发起升级', async () => {
  state.capability_ready = false
  await open(['VIEWER'])
  expect(screen.getByRole('checkbox')).toBeDisabled()
  expect(screen.getByRole('button', { name: '升级采集程序' })).toBeDisabled()
  expect(screen.getByText(/尚未登记这台盒子的升级兼容性/)).toBeInTheDocument()
})
it('回退指向已登记的当前部署，不允许上传代码', async () => {
  await open()
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: '回退上一健康版本' }))
  await waitFor(() => expect(mutate).toHaveBeenCalled())
  expect(mutate.mock.calls[0][0]).toBe(testPondQuery('/gateway-app-deployments/d1/rollback'))
  expect(mutate.mock.calls[0][2]).toEqual({ expected_version: 2 })
  expect(document.querySelector('input[type=file]')).toBeNull()
})

it('只列这台盒子型号能用的版本；型号还不知道时照旧全列', async () => {
  read.mockImplementation((path: string) => Promise.resolve(path === '/gateway-app-releases' ? [{ version: '1.1.0', target_hardware: 'ED1-V2' }, { version: '2.0.0', target_hardware: 'ED2-V1' }] : state))
  const versions = () => [...(screen.getByLabelText('已登记程序版本') as HTMLSelectElement).options].map(o => o.value).filter(Boolean)
  state.hardware = 'ED2-V1'
  await open()
  expect(versions()).toEqual(['2.0.0'])
  state.hardware = null
  fireEvent.click(screen.getByRole('button', { name: '刷新升级状态' }))
  await waitFor(() => expect(versions()).toEqual(['1.1.0', '2.0.0']))
})
