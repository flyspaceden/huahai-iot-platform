import { readFileSync } from 'node:fs'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { fakeBox, hex, renderedConfig, unhex } from '../test/gatewayDevice'
import type { Device } from './api'
import { boxDetail } from '../test/devicesMock'
import { BoxWifiDialog as PageDialog } from '../devices/dialogs/BoxWifi'
import BoxWifiDialog from './BoxWifiDialog'

const { read } = vi.hoisted(() => ({ read: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', read } }))
const INSTALLED = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'

const boxes: Array<() => Promise<void>> = []
afterEach(async () => { for (const dispose of boxes.splice(0)) await dispose(); vi.unstubAllGlobals() })
const device = { kind: 'GATEWAY', kind_label: '盒子', device_id: 'd1', gateway_id: 'g1', name: '1号盒', station_id: 'st1', unit_id: 'u1' } as Device

async function open(kind: 'ED1' | 'ED2', rows: unknown[] | Error = [{ id: INSTALLED, gateway_id: 'g1' }], session = true, onBase = false) {
  read.mockReset().mockImplementation(async () => { if (rows instanceof Error) throw rows; return rows })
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
it.each<[string, unknown[] | Error, boolean]>([['盒子里没有记录', [{ id: INSTALLED, gateway_id: 'g2' }], false], ['列表里找不到', [{ id: 'other', gateway_id: 'g1' }], true], ['列表读不了', new Error('FUNCTION_FORBIDDEN'), true]])('核对不了是不是这台（%s）：照常改，但不写盒子名', async (_, rows, session) => {
  const { onDone, submit, file } = await open('ED2', rows, session)
  submit('synthetic-new')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('插着的这台盒子 WiFi 已改好，正在重启。'), { timeout: 5000 })
  expect(await file()).toContain('WIFI_PASSWORD = "synthetic-new"')
})
