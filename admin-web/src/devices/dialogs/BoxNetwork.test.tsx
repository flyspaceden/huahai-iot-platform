// 联网方式弹窗：只显示用到的网；密码加密后才提交，留空沿用；服务端拒绝时说大白话。
import { generateKeyPairSync } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { boxInfo, boxNetwork, ids, networkDetail } from '../../test/devicesMock'
import type { BoxDetail } from '../devices.api'
import { BoxNetworkDialog } from './BoxNetwork'

const SECRET = 'test-pass-01'
const seal_key = generateKeyPairSync('rsa', { modulusLength: 3072 }).publicKey.export({ type: 'spki', format: 'der' }).toString('base64')
const request = vi.fn(), onDone = vi.fn(), onClose = vi.fn()
const client = { request, organizationPath: (_org: string, path: string) => path } as unknown as FarmClient
beforeEach(() => { request.mockReset().mockResolvedValue(boxNetwork()); onDone.mockReset() })

const open = (detail: BoxDetail = networkDetail({ seal_key })) => render(<BoxNetworkDialog client={client} org={ids.org} detail={detail} onClose={onClose} onDone={onDone} />)
const fill = (label: string | RegExp, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })
const choose = (name: string) => fireEvent.click(screen.getByRole('radio', { name }))
const save = () => fireEvent.click(screen.getByRole('button', { name: '保存' }))
const body = (call = 0) => request.mock.calls[call][2]

it('只选 4G 时不显示 WiFi 输入框；选了备用才显示', async () => {
  open()
  expect(screen.getByLabelText(/^WiFi 名称/)).toHaveValue('示例果园')
  fireEvent.click(screen.getByRole('checkbox', { name: '断了自动换到 WiFi' }))
  expect(screen.queryByLabelText(/^WiFi 名称/)).toBeNull()
  expect(screen.queryByLabelText('WiFi 密码')).toBeNull()
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('联网方式已保存'))
  expect(request.mock.calls[0].slice(0, 2)).toEqual([`/collection/gateways/${ids.twoBusBox}/network-settings`, 'PUT'])
  expect(body()).toEqual({ client_command_id: expect.any(String), primary: 'LTE', backup: false, lte_apn: '', wifi_ssid: null, wifi_password_sealed: null, keep_wifi_password: false, via: 'REMOTE' })
})

it('只选 WiFi 时不显示接入点', () => {
  open()
  choose('WiFi')
  expect(screen.getByRole('checkbox', { name: '断了自动换到 4G' })).toBeChecked()
  fireEvent.click(screen.getByRole('checkbox'))
  expect(screen.queryByLabelText('4G 接入点')).toBeNull()
})

it('新密码加密后才提交，明文不进请求、存储和日志', async () => {
  const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map(name => vi.spyOn(console, name))
  request.mockRejectedValueOnce(Object.assign(new Error('x'), { reasonCode: 'HTTP_500', status: 500 }))
  open()
  fill(/^WiFi 名称/, '示例果园2'); fill('WiFi 密码', SECRET)
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent('还不确定有没有保存成功')
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(body()).toMatchObject({ wifi_ssid: '示例果园2', keep_wifi_password: false })
  expect(atob(body().wifi_password_sealed)).toHaveLength(384)
  // 每次加密结果都不同：结果不明时必须原样重发，不能重新加密
  expect(body(1)).toEqual(body(0))
  const traces = JSON.stringify([request.mock.calls, onDone.mock.calls, { ...localStorage }, { ...sessionStorage }, logs.map(log => log.mock.calls)]) + window.location.href
  expect(traces).not.toContain(SECRET)
  logs.forEach(log => log.mockRestore())
})

it('名称没变、密码留空：沿用盒子里存的；名称变了不让留空', async () => {
  open()
  expect(screen.getByLabelText('WiFi 密码')).toHaveAttribute('placeholder', '已保存，不改就留空')
  fill(/^WiFi 名称/, '示例果园2')
  expect(screen.getByLabelText('WiFi 密码')).not.toHaveAttribute('placeholder')
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent('换了 WiFi 名称，要重新填密码')
  expect(request).not.toHaveBeenCalled()
  fill(/^WiFi 名称/, '示例果园')
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(body()).toMatchObject({ wifi_ssid: '示例果园', wifi_password_sealed: null, keep_wifi_password: true })
})

it.each([['FAILED', 'WIFI_AUTH_FAILED'], ['FAILED', 'WIFI_PASSWORD_MISSING'], ['FAILED', 'PASSWORD_UNREADABLE'], ['EXPIRED', null]] as const)('上一版 %s %s：名称没变也要重填密码', async (status, reason_code) => {
  open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, status, reason_code } }))
  expect(screen.getByLabelText('WiFi 密码')).not.toHaveAttribute('placeholder')
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent('上次这个 WiFi 没连上，请重新填密码')
  expect(request).not.toHaveBeenCalled()
  fill('WiFi 密码', SECRET)
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(body()).toMatchObject({ keep_wifi_password: false, wifi_password_sealed: expect.any(String) })
})

it.each([['WIFI_AUTH_FAILED', false], ['WIFI_PASSWORD_MISSING', false], ['PASSWORD_UNREADABLE', false], ['WIFI_NOT_FOUND', true]] as const)('主用通了、备用没通（%s）：密码可以留空是 %s', (backup_reason, blank) => {
  open(networkDetail({ seal_key, reported: { ...boxNetwork().reported!, backup_ok: false, backup_reason } }))
  expect(screen.getByLabelText('WiFi 密码').hasAttribute('placeholder')).toBe(blank)
})

it('没连上的是新名称：改回盒子里存着的那个，密码可以留空', async () => {
  open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, wifi_ssid_hex: 'e69e9ce59bad', status: 'FAILED', reason_code: 'WIFI_AUTH_FAILED' } }))
  expect(screen.getByLabelText(/^WiFi 名称/)).toHaveValue('果园')
  expect(screen.getByLabelText('WiFi 密码')).not.toHaveAttribute('placeholder')
  fill(/^WiFi 名称/, '示例果园')
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(body()).toMatchObject({ wifi_ssid: '示例果园', keep_wifi_password: true })
})

it('没换成但和密码无关：密码照样可以留空', () => {
  open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, status: 'FAILED', reason_code: 'LTE_NO_SIM' } }))
  expect(screen.getByLabelText('WiFi 密码')).toHaveAttribute('placeholder', '已保存，不改就留空')
})

it.each([['WIFI_PASSWORD_REQUIRED', 409, '上次这个 WiFi 没连上，请重新填密码'], ['NETWORK_SWITCH_UNSUPPORTED', 409, '服务端说明'], ['DEPENDENCY_NOT_READY', 503, '现在不能远程改 WiFi 密码，请用 USB 改']])('保存被拒绝 %s：说大白话，还能接着改', async (reasonCode, status, text) => {
  request.mockRejectedValueOnce(Object.assign(new Error('服务端说明'), { reasonCode, status }))
  open()
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent(text)
  expect(screen.getByLabelText(/^WiFi 名称/)).toBeEnabled()
})

it('没有加密钥匙：提示用 USB，密码不能填，别的照样能存', async () => {
  open(networkDetail({ seal_key: null }))
  expect(screen.getByText('现在不能远程改 WiFi 密码，请用 USB 改')).toBeVisible()
  expect(screen.getByLabelText('WiFi 密码')).toBeDisabled()
  fill(/^WiFi 名称/, '示例果园2')
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent('请用 USB 改')
  expect(request).not.toHaveBeenCalled()
  fill(/^WiFi 名称/, '示例果园'); fill('4G 接入点', 'cmnet')
  save()
  await waitFor(() => expect(onDone).toHaveBeenCalled())
  expect(body()).toMatchObject({ lte_apn: 'cmnet', keep_wifi_password: true })
})

it('盒子离线：能存，并说明上线后才会取、可以用 USB 改', () => {
  open({ ...networkDetail({ seal_key }), box: boxInfo('OFFLINE') })
  expect(screen.getByText('盒子离线，上线后才会取。急用请到现场用 USB 改。')).toBeVisible()
  expect(screen.getByRole('button', { name: '保存' })).toBeEnabled()
})

it('盒子没在用这份设置：先填盒子现在存着的名称，不把旧的填回去', () => {
  const one = boxNetwork()
  open(networkDetail({ desired: { ...one.desired!, status: 'OVERRIDDEN' }, reported: { ...one.reported!, wifi_ssid_hex: 'e69e9ce59bad' } }))
  expect(screen.getByLabelText(/^WiFi 名称/)).toHaveValue('果园')
})
