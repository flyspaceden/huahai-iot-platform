import { webcrypto } from 'node:crypto'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import GatewayOnboardingWorkspace from './GatewayOnboardingWorkspace'
import type { Station } from './types'

const { read, mutate, select, serial } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn(), select: vi.fn(), serial: { probe: vi.fn(), install: vi.fn(), close: vi.fn() } }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
vi.mock('./gatewaySerial', () => ({ GatewaySerial: { supported: () => true, select } }))
const station = { id: 'station-1', code: 'S1', name: '甲基地' } as Station
const base = { id: 'session-1', gateway_id: 'gw-1', station_id: 'station-1', name: '新盒子', install_position: '', phase: 'DRAFT', version: 1, error_code: null, ready_at: null }
beforeEach(() => {
  vi.clearAllMocks()
  vi.stubGlobal('crypto', webcrypto)
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-install') ? [{ bundle_id: 'bundle-1', version: '1.1.0' }] : [])
  select.mockResolvedValue(serial)
  serial.probe.mockResolvedValue({ hardware: 'ED1-V2', vendor_firmware: '2.1.6', uid: 'abcdef123456', free_bytes: 1000000, existing_identity: false })
  serial.close.mockResolvedValue(undefined)
})
afterEach(() => vi.unstubAllGlobals())
it('普通管理员从名称建档，不输入节点或密钥', async () => {
  mutate.mockResolvedValue(base)
  render(<GatewayOnboardingWorkspace station={station} roles={['STATION_OPERATOR']} onReady={vi.fn()} />)
  await screen.findByRole('button', { name: '创建接入档案' })
  fireEvent.change(screen.getByLabelText('网关名称'), { target: { value: '新盒子' } })
  await waitFor(() => expect(screen.getByRole('button', { name: '创建接入档案' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '创建接入档案' }))
  await screen.findByRole('button', { name: '连接并检测盒子' })
  expect(mutate).toHaveBeenCalledWith('/gateway-onboardings', 'POST', expect.objectContaining({ name: '新盒子', station_id: 'station-1', serial_no: null }), expect.objectContaining({ idempotencyKey: expect.any(String) }))
  expect(screen.queryByText('设备密码')).not.toBeInTheDocument()
})
it('设备检测后提交严格版本，并等待云端进度', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-install') ? [] : [base])
  mutate.mockResolvedValue({ ...base, phase: 'DETECTED', version: 2 })
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  await waitFor(() => expect(mutate).toHaveBeenCalledWith('/gateway-onboardings/session-1/probe', 'POST', expect.objectContaining({ expected_version: 1, hardware: 'ED1-V2' }), expect.objectContaining({ version: 1 })))
})
it('已就绪由服务端状态显示，并进入新增传感器', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-install') ? [] : [{ ...base, phase: 'READY' }])
  const ready = vi.fn()
  render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={ready} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  expect(screen.getAllByText('网关已就绪').length).toBeGreaterThan(0)
  fireEvent.click(screen.getByRole('button', { name: '添加传感器' }))
  expect(ready).toHaveBeenCalledOnce()
  expect(select).not.toHaveBeenCalled()
})
it('换基地立即释放旧串口并丢弃延迟检测结果', async () => {
  read.mockImplementation(async (path: string) => path.startsWith('/gateway-install') ? [] : [base])
  let resolve!: (v: unknown) => void
  serial.probe.mockImplementation(() => new Promise(r => { resolve = r }))
  const { rerender } = render(<GatewayOnboardingWorkspace station={station} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  fireEvent.click(await screen.findByRole('button', { name: '查看并继续' }))
  fireEvent.click(screen.getByRole('button', { name: '连接并检测盒子' }))
  await waitFor(() => expect(serial.probe).toHaveBeenCalled())
  rerender(<GatewayOnboardingWorkspace station={{ ...station, id: 'station-2', name: '乙基地' }} roles={['ORG_ADMIN']} onReady={vi.fn()} />)
  await act(async () => resolve({ hardware: 'ED1-V2', vendor_firmware: '2.1.6' }))
  expect(serial.close).toHaveBeenCalled()
  expect(mutate).not.toHaveBeenCalled()
})
it('只读账号不创建档案，服务未配置不显示接入成功', async () => {
  read.mockRejectedValue({ reasonCode: 'ONBOARDING_NOT_CONFIGURED' })
  render(<GatewayOnboardingWorkspace station={station} roles={['VIEWER']} onReady={vi.fn()} />)
  await screen.findByRole('alert')
  expect(screen.queryByRole('button', { name: '创建接入档案' })).not.toBeInTheDocument()
  expect(screen.queryByText('网关已就绪')).not.toBeInTheDocument()
})
