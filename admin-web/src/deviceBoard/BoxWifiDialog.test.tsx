import { readFileSync } from 'node:fs'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { fakeBox, hex, renderedConfig, unhex } from '../test/gatewayDevice'
import { ED2 } from '../test/boxModelFixtures'
import type { Device } from './api'
import { boxDetail } from '../test/devicesMock'
import { BoxWifiDialog as PageDialog } from '../devices/dialogs/BoxWifi'
import BoxWifiDialog from './BoxWifiDialog'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const INSTALLED = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'

const bundles = [{ bundle_id: 'b', version: '2.2.0', latest: true, ...ED2 }]
const boxes: Array<() => Promise<void>> = []
afterEach(async () => { for (const dispose of boxes.splice(0)) await dispose(); vi.unstubAllGlobals() })
const device = { kind: 'GATEWAY', kind_label: '盒子', device_id: 'd1', gateway_id: 'g1', name: '1号盒', station_id: 'st1', unit_id: 'u1' } as Device

async function open(kind: 'ED1' | 'ED2', rows: unknown[] | Error = [{ id: INSTALLED, gateway_id: 'g1' }], session = true, onBase = false, lookup: unknown = new Error('没有准备')) {
  read.mockReset().mockImplementation(async (path: string) => { if (path === '/gateway-install-bundles') return bundles; if (rows instanceof Error) throw rows; return rows })
  mutate.mockReset().mockImplementation(async () => { if (lookup instanceof Error) throw lookup; return lookup })
  const box = await fakeBox(kind); boxes.push(box.dispose)
  const full = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'), kind === 'ED2' ? 'WIFI' : 'LTE')
  const config = session ? full : full.replace(/^ONBOARDING_SESSION_ID.*\n/m, '')
  await box.run(`import binascii\nwith open('/device_config.py','wb') as f: f.write(binascii.unhexlify('${hex(config)}'))`)
  await box.set({ wifi: { ssid: '新路由', password: 'synthetic-new' } })
  const onDone = vi.fn(), fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  const page = boxDetail()
  render(onBase ? <PageDialog client={{} as never} org="o" detail={{ ...page, box: { ...page.box, ...device, unit_id: null, place: 'STATION' } as typeof page.box, unit: { ...page.unit!, unit_id: 'hidden', unit_type: 'STATION' } }} onClose={vi.fn()} onDone={onDone} />
    : <BoxWifiDialog device={device} onClose={vi.fn()} onDone={onDone} />)
  const submit = (password: string) => {
    fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '新路由' } })
    fireEvent.change(screen.getByLabelText(/^WiFi 密码/), { target: { value: password } })
    fireEvent.click(screen.getByRole('button', { name: '连接盒子并修改' }))
  }
  return { box, config, onDone, fetch, submit, file: async () => unhex((await box.snapshot()).files['device_config.py']) }
}

it('密码不对时盒子不改、输入保留；改对后写进盒子，WiFi 不进请求', async () => {
  const { config, onDone, fetch, submit, file } = await open('ED2')
  submit('synthetic-bad')
  expect(await screen.findByText('WiFi 密码不对，或信号太弱')).toBeInTheDocument()
  expect(await file()).toBe(config)
  expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue('synthetic-bad')
  await screen.findByRole('button', { name: '连接盒子并修改' })
  submit('synthetic-new')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('WiFi 已改好：1号盒。盒子正在重启。'), { timeout: 5000 })
  expect(await file()).toContain('WIFI_SSID = "新路由"\nWIFI_PASSWORD = "synthetic-new"\n')
  expect(fetch).not.toHaveBeenCalled()
  expect(JSON.stringify(read.mock.calls)).not.toMatch(/新路由|synthetic/)
})
it('接上的是 4G 盒子：说明原因，文件不变，密码清掉', async () => {
  const { config, submit, file } = await open('ED1')
  submit('synthetic-new')
  expect(await screen.findByText('这台盒子用 4G 上网，没有 WiFi 可改。')).toBeInTheDocument()
  expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue('')
  expect(await file()).toBe(config)
})
it('插着的是另一台盒子：写之前就拒绝，也不试连', async () => {
  const { box, config, submit, file } = await open('ED2', [{ id: 'other', gateway_id: 'g1' }, { id: INSTALLED, gateway_id: 'g2' }])
  submit('synthetic-new')
  expect(await screen.findByText('插着的不是这台盒子，请换成这台，或到它自己的页面里改。')).toBeInTheDocument()
  expect(await file()).toBe(config)
  expect((await box.snapshot()).network).toEqual([])
})
it('装在基地上的盒子也核对是不是这台', async () => {
  const { config, submit, file } = await open('ED2', [{ id: INSTALLED, gateway_id: 'g2' }], true, true)
  submit('synthetic-new')
  expect(await screen.findByText('插着的不是这台盒子，请换成这台，或到它自己的页面里改。')).toBeInTheDocument()
  expect(read.mock.calls[0][0]).toContain('unit_id=hidden')
  expect(await file()).toBe(config)
})
const UNLISTED: Array<[string, unknown[] | Error, boolean]> = [['盒子里没有记录', [{ id: INSTALLED, gateway_id: 'g2' }], false], ['列表里找不到', [{ id: 'other', gateway_id: 'g1' }], true], ['列表读不了', new Error('FUNCTION_FORBIDDEN'), true]]
it.each(UNLISTED)('这口塘的列表里对不上（%s）：再认一次，认出是这台才改', async (_, rows, session) => {
  const { onDone, submit, file } = await open('ED2', rows, session, false, { state: 'INSTALLED', gateway_id: 'g1', name: '1号盒', place: '甲' })
  submit('synthetic-new')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('WiFi 已改好：1号盒。盒子正在重启。'), { timeout: 5000 })
  expect(await file()).toContain('WIFI_PASSWORD = "synthetic-new"')
  const [path, method, body] = mutate.mock.calls[0]
  expect([path, method]).toEqual(['/gateway-onboardings/lookup?unit_id=u1', 'POST'])
  expect(body).toEqual({ uid: expect.stringMatching(/^[0-9a-f]{12}$/), model: 'ED2-V1', existing_identity: true, ...(session ? { session_id: INSTALLED } : {}) })
})
it.each<[string, unknown, RegExp]>([
  ['别的塘的盒子', { state: 'INSTALLED', gateway_id: 'g2', name: '2号盒', place: '乙' }, /插着的不是这台盒子/], ['没登记过的新盒子', { state: 'NEW' }, /插着的不是这台盒子/],
  ['看不到是谁的', { state: 'REGISTERED' }, /认不出插着的是哪台盒子，WiFi 没有改/], ['断网', new Error('x'), /没有查到插着的是哪台盒子，WiFi 没有改/],
  ['查得太频繁', Object.assign(new Error('x'), { reasonCode: 'RATE_LIMITED', status: 429 }), /查得太频繁了/],
])('再认一次是%s：不改，也不试连', async (_, lookup, text) => {
  const { box, config, onDone, submit, file } = await open('ED2', [], true, false, lookup)
  submit('synthetic-new')
  expect(await screen.findByText(text, {}, { timeout: 5000 })).toBeInTheDocument()
  expect(await file()).toBe(config)
  expect((await box.snapshot()).network.filter(item => /connect/.test(item))).toEqual([])
  expect(onDone).not.toHaveBeenCalled()
})
it('没装在塘或地块上的盒子核对不了是哪台：不给改', async () => {
  await open('ED2')
  cleanup()
  render(<BoxWifiDialog device={{ ...device, unit_id: null }} onClose={vi.fn()} onDone={vi.fn()} />)
  expect(screen.getByRole('alert')).toHaveTextContent('先装好')
  expect(screen.getByRole('button', { name: '连接盒子并修改' })).toBeDisabled()
})
it('没改成：线还在就让盒子自己重启；线断了就说要断电再通电', async () => {
  const { box, submit } = await open('ED2')
  const resets = async () => (await box.snapshot()).events.filter(event => event.to === 'reset').length
  submit('synthetic-bad')
  await screen.findByText('WiFi 密码不对，或信号太弱')
  await waitFor(async () => expect(await resets()).toBe(1))
  expect(screen.queryByText(/断电再通电/)).toBeNull()
  await screen.findByRole('button', { name: '连接盒子并修改' })
  read.mockImplementation(async () => { box.unplug(); return [{ id: INSTALLED, gateway_id: 'g1' }] })
  submit('synthetic-new')
  expect(await screen.findByText('不接着改，就给盒子断电再通电，它才会接着工作。')).toBeInTheDocument()
})
