import { readFileSync } from 'node:fs'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import type { FarmClient } from '../../api/farm'
import { boxDetail, ids, twoBusDetail } from '../../test/devicesMock'
import { fakeBox, hex, renderedConfig, unhex } from '../../test/gatewayDevice'
import { BoxSettings } from '../box/BoxCards'
import { BoxCameraDialog } from './BoxCamera'

const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: { mode: 'api', read, mutate } }))
const INSTALLED = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'
const PASSWORD = `q"x\\y$&$2'~`
const boxes: Array<() => Promise<void>> = []
afterEach(async () => { for (const dispose of boxes.splice(0)) await dispose(); vi.unstubAllGlobals(); vi.restoreAllMocks() })

it('相机设置只在 ED2 盒子上出现', () => {
  const view = render(<BoxSettings client={{} as FarmClient} org={ids.org} onSaved={vi.fn()} detail={boxDetail()} can={() => true} upgrade="" onDialog={vi.fn()} />)
  expect(screen.queryByRole('button', { name: '改相机设置' })).toBeNull()
  view.unmount()
  const onDialog = vi.fn()
  render(<BoxSettings client={{} as FarmClient} org={ids.org} onSaved={vi.fn()} detail={twoBusDetail()} can={() => true} upgrade="" onDialog={onDialog} />)
  fireEvent.click(screen.getByRole('button', { name: '改相机设置' }))
  expect(onDialog).toHaveBeenCalledWith('camera')
})

it('选“否”时不出现 DO 通道和开机等待；写进盒子后密码不出浏览器', async () => {
  read.mockReset().mockImplementation(async (path: string) => path === '/gateway-install-bundles' ? [] : [{ id: INSTALLED, gateway_id: 'g1' }])
  mutate.mockReset()
  const box = await fakeBox('ED2'); boxes.push(box.dispose)
  const config = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'))
  await box.run(`import binascii\nwith open('/device_config.py','wb') as f: f.write(binascii.unhexlify('${hex(config)}'))`)
  const fetch = vi.fn(); vi.stubGlobal('fetch', fetch)
  const logs = (['log', 'info', 'warn', 'error', 'debug'] as const).map(name => vi.spyOn(console, name))
  const page = twoBusDetail(), onDone = vi.fn()
  render(<BoxCameraDialog client={{} as never} org="o" detail={{ ...page, box: { ...page.box, gateway_id: 'g1', station_id: 'st1' }, unit: { ...page.unit!, unit_id: 'u1' } }} onClose={vi.fn()} onDone={onDone} />)

  expect(screen.queryByText('DO 通道')).toBeNull()
  expect(screen.queryByLabelText(/^开机等待/)).toBeNull()
  fireEvent.click(screen.getByRole('radio', { name: '是' }))
  expect(screen.getByText('DO 通道')).toBeVisible()
  expect(screen.getByLabelText(/^开机等待/)).toBeVisible()
  fireEvent.click(screen.getByRole('radio', { name: '否' }))
  expect(screen.queryByText('DO 通道')).toBeNull()

  fireEvent.change(screen.getByLabelText(/^相机密码/), { target: { value: PASSWORD } })
  fireEvent.click(screen.getByRole('button', { name: '写进盒子' }))
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启'), { timeout: 5000 })

  const written = JSON.parse(unhex((await box.snapshot()).files['camera_settings.json']))
  expect(written).toEqual({ schema: 'HH-CAMERA-SETTINGS-v1', user: 'admin', password: PASSWORD, lan_address: '192.168.50.100', dome_relay: false, preset_wait_s: 8 })
  const leaked = (value: unknown) => JSON.stringify(value).includes(JSON.stringify(PASSWORD).slice(1, -1)) || String(value).includes(PASSWORD)
  expect(fetch).not.toHaveBeenCalled()
  expect(leaked([read.mock.calls, mutate.mock.calls])).toBe(false)
  for (const spy of logs) expect(leaked(spy.mock.calls)).toBe(false)
  for (const storage of [localStorage, sessionStorage]) expect(leaked(Object.entries({ ...storage }))).toBe(false)
})
