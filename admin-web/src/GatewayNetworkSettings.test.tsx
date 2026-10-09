import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import GatewayNetworkSettings from './GatewayNetworkSettings'
const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: api }))
const state = { version: 0, supported: true, ready: true, online: true, current_mode: 'LTE', device_busy: false, status: null, request_id: null }
beforeEach(() => { api.read.mockReset().mockResolvedValue(state); api.mutate.mockReset() })
it('requires usable device and renders disabled old firmware', async () => {
  api.read.mockResolvedValue({ ...state, supported: false })
  render(<GatewayNetworkSettings gatewayId="box" canEdit />)
  await screen.findByText(/当前仅支持 ED1/)
  expect(screen.getByRole('button', { name: '切换到 4G' })).toBeDisabled()
})
it('submits wifi privately and distinguishes pending from applied', async () => {
  api.mutate.mockResolvedValue({ ...state, version: 1, status: 'PENDING', request_id: 'new' })
  render(<GatewayNetworkSettings gatewayId="box" canEdit />)
  await waitFor(() => expect(screen.getByRole('radio', { name: /Wi-Fi/ })).toBeEnabled())
  fireEvent.click(screen.getByRole('radio', { name: /Wi-Fi/ }))
  fireEvent.change(screen.getByLabelText('Wi-Fi 名称'), { target: { value: 'field-router' } })
  fireEvent.change(screen.getByLabelText('Wi-Fi 密码'), { target: { value: 'preview-test-password' } })
  fireEvent.click(screen.getByRole('button', { name: '切换到 Wi-Fi' }))
  await screen.findByText('等待盒子接收')
  expect(api.mutate).toHaveBeenCalledWith('/gateways/box/network-settings', 'POST', expect.objectContaining({ mode: 'WIFI', ssid: 'field-router', password: 'preview-test-password' }), expect.any(Object))
  expect(screen.queryByText('切换已生效')).not.toBeInTheDocument()
  expect(screen.getByLabelText('Wi-Fi 密码')).toHaveValue('')
})
it('uncertain submission reuses exact request and freezes edits', async () => {
  api.mutate.mockRejectedValueOnce(new Error('response lost')).mockResolvedValueOnce({ ...state, version: 1, status: 'SENT' })
  render(<GatewayNetworkSettings gatewayId="box" canEdit />)
  await waitFor(() => expect(screen.getByRole('button', { name: '切换到 4G' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '切换到 4G' }))
  await screen.findByRole('button', { name: '重试同一次提交' })
  expect(screen.getByRole('radio', { name: /Wi-Fi/ })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重试同一次提交' }))
  await waitFor(() => expect(api.mutate).toHaveBeenCalledTimes(2))
  expect(api.mutate.mock.calls[0]).toEqual(api.mutate.mock.calls[1])
})
it('read-only users cannot submit', async () => {
  render(<GatewayNetworkSettings gatewayId="box" canEdit={false} />)
  await waitFor(() => expect(screen.getByRole('button', { name: '切换到 4G' })).toBeDisabled())
  expect(api.mutate).not.toHaveBeenCalled()
})
it('explains the maintenance gate without offering a network switch', async () => {
  api.read.mockResolvedValue({ ...state, device_busy: true, maintenance_busy: true })
  render(<GatewayNetworkSettings gatewayId="box" canEdit />)
  await screen.findByText(/正在试采、改址或等待改址核对/)
  expect(screen.getByRole('button', { name: '切换到 4G' })).toBeDisabled()
  expect(api.mutate).not.toHaveBeenCalled()
})
