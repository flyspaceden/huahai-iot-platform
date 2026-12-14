import { readFileSync } from 'node:fs'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { fakeBox, hex, renderedConfig, unhex } from '../test/gatewayDevice'
import type { Device } from './api'
import BoxWifiDialog from './BoxWifiDialog'

const boxes: Array<() => Promise<void>> = []
afterEach(async () => { for (const dispose of boxes.splice(0)) await dispose(); vi.unstubAllGlobals() })
const device = { kind: 'GATEWAY', kind_label: '盒子', device_id: 'd1', gateway_id: 'g1', name: '1号盒' } as Device

async function open(kind: 'ED1' | 'ED2') {
  const box = await fakeBox(kind); boxes.push(box.dispose)
  const config = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'), kind === 'ED2' ? 'WIFI' : 'LTE')
  await box.run(`import binascii\nwith open('/device_config.py','wb') as f: f.write(binascii.unhexlify('${hex(config)}'))`)
  await box.set({ wifi: { ssid: '新路由', password: 'synthetic-new' } })
  const onDone = vi.fn(), fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  render(<BoxWifiDialog device={device} onClose={vi.fn()} onDone={onDone} />)
  const submit = (password: string) => {
    fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '新路由' } })
    fireEvent.change(screen.getByLabelText(/^WiFi 密码/), { target: { value: password } })
    fireEvent.click(screen.getByRole('button', { name: '连接盒子并修改' }))
  }
  return { box, config, onDone, fetch, submit, file: async () => unhex((await box.snapshot()).files['device_config.py']) }
}

it('密码不对时盒子不改、输入保留；改对后写进盒子，不发任何请求', async () => {
  const { config, onDone, fetch, submit, file } = await open('ED2')
  submit('synthetic-bad')
  expect(await screen.findByText('WiFi 密码不对')).toBeInTheDocument()
  expect(await file()).toBe(config)
  expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue('synthetic-bad')
  await screen.findByRole('button', { name: '连接盒子并修改' })
  submit('synthetic-new')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('WiFi 已改好：1号盒。盒子正在重启。'), { timeout: 5000 })
  expect(await file()).toContain('WIFI_SSID = "新路由"\nWIFI_PASSWORD = "synthetic-new"\n')
  expect(fetch).not.toHaveBeenCalled()
})
it('接上的是 4G 盒子：说明原因，文件不变，密码清掉', async () => {
  const { config, submit, file } = await open('ED1')
  submit('synthetic-new')
  expect(await screen.findByText('这台盒子用 4G 上网，没有 WiFi 可改。')).toBeInTheDocument()
  expect(screen.getByLabelText(/^WiFi 密码/)).toHaveValue('')
  expect(await file()).toBe(config)
})
