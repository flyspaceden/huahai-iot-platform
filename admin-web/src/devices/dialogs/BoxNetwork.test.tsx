// 联网方式弹窗：只显示用到的网；密码加密后才提交，留空沿用；服务端拒绝时说大白话。
import { generateKeyPairSync } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { boxInfo, boxNetwork, ids, networkDetail } from '../../test/devicesMock'
import { fakeBox, renderedConfig, unhex } from '../../test/gatewayDevice'
import type { BoxDetail } from '../devices.api'
import { BoxNetworkDialog } from './BoxNetwork'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: api }))
const boxes: Array<() => Promise<void>> = []
afterEach(async () => { for (const dispose of boxes.splice(0)) await dispose(); vi.unstubAllGlobals(); Reflect.deleteProperty(navigator, 'serial') })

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
  expect(await screen.findByRole('alert')).toHaveTextContent(status === 'EXPIRED' ? '存的密码已过期，请重新填' : '上次这个 WiFi 没连上，请重新填密码')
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

it('没有加密钥匙：提示用 USB，新密码不能远程存，别的照样能存', async () => {
  open(networkDetail({ seal_key: null }))
  expect(screen.getByText('现在不能远程改 WiFi 密码，请用 USB 改')).toBeVisible()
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

it('密码过期、从没试过：不说“上次没连上”', async () => {
  open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, status: 'EXPIRED' } }))
  save()
  expect(await screen.findByRole('alert')).toHaveTextContent('存的密码已过期，请重新填')
})

describe('用 USB 改', () => {
  const SESSION = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'
  const offline = () => ({ ...networkDetail({ seal_key }), box: { ...boxInfo('OFFLINE'), gateway_id: ids.twoBusBox } })
  const usb = () => screen.getByRole('button', { name: '用 USB 改' })
  async function plugged(gateway = ids.twoBusBox) {
    const box = await fakeBox('ED2'); boxes.push(box.dispose)
    await writeFile(join(box.root, 'device_config.py'), renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8')) + `\nONBOARDING_SESSION_ID = '${SESSION}'\n`)
    api.read.mockReset().mockImplementation(async (path: string) => path === '/gateway-install-bundles' ? [] : [{ id: SESSION, gateway_id: gateway }])
    const one = boxNetwork()
    request.mockImplementation(async (_path, _method, sent) => ({ ...one, desired: { ...one.desired!, version: 9, primary: sent.primary, backup: sent.backup, wifi_ssid_hex: sent.wifi_ssid === null ? null : Array.from(new TextEncoder().encode(sent.wifi_ssid), byte => byte.toString(16).padStart(2, '0')).join(''), via: sent.via, status: 'PENDING' } }))
    return box
  }

  it('在线又能远程改时没有这个入口；离线或没有加密钥匙时才有', async () => {
    await plugged()
    const view = open()
    expect(screen.queryByRole('button', { name: '用 USB 改' })).toBeNull()
    view.unmount()
    const second = open(offline())
    expect(usb()).toBeEnabled()
    second.unmount()
    open(networkDetail({ seal_key: null }))
    expect(usb()).toBeEnabled()
    expect(screen.getByLabelText('WiFi 密码')).toBeEnabled()
  })

  it('登记了还没写进去：盒子上线、能远程改，也留着这个入口', async () => {
    await plugged()
    const view = open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, via: 'USB', status: 'PENDING' } }))
    expect(usb()).toBeEnabled()
    view.unmount()
    open(networkDetail({ seal_key, desired: { ...boxNetwork().desired!, via: 'USB', status: 'APPLIED' } }))
    expect(screen.queryByRole('button', { name: '用 USB 改' })).toBeNull()
  })

  it('浏览器不支持串口：说清楚要用什么，按钮不能点', () => {
    open(offline())
    expect(usb()).toBeDisabled()
    expect(screen.getByText(/在电脑上用 Chrome 或 Edge/)).toBeVisible()
  })

  it('先试通、再登记、再写进盒子并重启；密码不进请求', async () => {
    const box = await plugged()
    await box.set({ wifi: { ssid: '示例果园2', password: SECRET } })
    open(offline())
    fill(/^WiFi 名称/, '示例果园2'); fill('WiFi 密码', SECRET)
    fireEvent.click(usb())
    await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启', { pending: false, written: 9 }), { timeout: 15000 })
    expect(request).toHaveBeenCalledTimes(1)
    expect(body()).toMatchObject({ via: 'USB', wifi_ssid: '示例果园2', wifi_password_sealed: null, keep_wifi_password: false })
    expect(JSON.stringify([request.mock.calls, api.read.mock.calls, api.mutate.mock.calls, onDone.mock.calls, { ...localStorage }, { ...sessionStorage }])).not.toContain(SECRET)
    const written = JSON.parse(unhex((await box.snapshot()).files['network_settings.json']))
    expect(written.current).toEqual({ version: 9, primary: 'LTE', backup: true, lte: { apn: '' }, wifi: { ssid: '示例果园2', password: SECRET } })
    expect((await box.snapshot()).events.at(-1)?.to).toBe('reset')
  }, 20000)

  it('只用 WiFi：填了密码连装机 WiFi 一起改；密码留空就不动它', async () => {
    const box = await plugged(), config = async () => unhex((await box.snapshot()).files['device_config.py'])
    await box.set({ wifi: { ssid: '示例果园', password: SECRET } })
    const only = { ...offline(), settings: networkDetail({ seal_key, desired: null, reported: { ...boxNetwork().reported!, link: 'WIFI' } }).settings }
    const view = open(only)
    fill('WiFi 密码', SECRET)
    fireEvent.click(usb())
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1), { timeout: 15000 })
    expect(await config()).toContain(SECRET)
    view.unmount()
    const before = await config()
    open(only)
    fireEvent.click(usb())
    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(2), { timeout: 15000 })
    expect(await config()).toBe(before)
    expect(body(1)).toMatchObject({ primary: 'WIFI', backup: false, keep_wifi_password: true })
  }, 30000)

  it('test_wrong_box_plugged_is_refused', async () => {
    const box = await plugged(ids.otherBox)
    open(offline())
    fill('WiFi 密码', SECRET)
    fireEvent.click(usb())
    expect(await screen.findByText(/插着的不是这台盒子/, undefined, { timeout: 15000 })).toBeVisible()
    expect(request).not.toHaveBeenCalled()
    expect((await box.snapshot()).files['network_settings.json']).toBeUndefined()
  }, 20000)

  it('没试通：不登记、不写，填的内容还在', async () => {
    const box = await plugged()
    await box.set({ lte: { sim: false, signal: 22, dial: true, platform: true, on: false } })
    open(offline())
    fill('WiFi 密码', SECRET)
    fireEvent.click(usb())
    expect(await screen.findByText(/没读到 SIM 卡/, undefined, { timeout: 15000 })).toBeVisible()
    expect(request).not.toHaveBeenCalled()
    expect(screen.getByLabelText('WiFi 密码')).toHaveValue(SECRET)
    expect((await box.snapshot()).files['network_settings.json']).toBeUndefined()
  }, 20000)

  it('登记结果不明：不写盒子，只能再点“用 USB 改”，用同一个编号重发', async () => {
    const box = await plugged()
    request.mockRejectedValueOnce(Object.assign(new Error('x'), { reasonCode: 'HTTP_500', status: 500 }))
    open(offline())
    fill('WiFi 密码', SECRET)
    fireEvent.click(usb())
    expect(await screen.findByText(/还不确定有没有保存成功/, undefined, { timeout: 15000 })).toBeVisible()
    expect((await box.snapshot()).files['network_settings.json']).toBeUndefined()
    expect(screen.getByRole('button', { name: '保存' })).toBeDisabled()
    // 线已经拔了也关得掉，先提示一句
    onClose.mockReset()
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(onClose).not.toHaveBeenCalled()
    expect(screen.getByText(/后台可能已经记下/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    expect(onClose).toHaveBeenCalledTimes(1)
    fireEvent.click(usb())
    await waitFor(() => expect(onDone).toHaveBeenCalled(), { timeout: 15000 })
    expect(body(1)).toEqual(body(0))
  }, 30000)
})
