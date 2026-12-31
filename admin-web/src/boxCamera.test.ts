import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { afterEach, expect, it, vi } from 'vitest'
import { cameraFile, cameraProblem, CameraRejected, DEFAULT_CAMERA, type CameraSettings } from './boxCamera'
import { GatewaySerial } from './gatewaySerial'
import { fakeBox, hex, renderedConfig, unhex } from './test/gatewayDevice'

const PASSWORD = `p"a\\b$&$1'~`
const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })

async function box() {
  const device = await fakeBox('ED2'), serial = await GatewaySerial.select()
  disposals.push(async () => { await serial.close(); await device.dispose() })
  const config = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'))
  await device.run(`import binascii\nwith open('/device_config.py','wb') as f: f.write(binascii.unhexlify('${hex(config)}'))`)
  return { device, serial }
}

it('规则：密码 8–32 位可见英文字符、网口地址、开机等待只在继电器供电时查、预置位等待 2–30 秒', () => {
  const ok: CameraSettings = { ...DEFAULT_CAMERA, password: PASSWORD }
  expect(cameraProblem(ok)).toBeNull()
  for (const bad of [
    { password: '1234567' }, { password: 'x'.repeat(33) }, { password: '密码密码密码密码' }, { password: 'has space' },
    { user: '' }, { user: 'u'.repeat(33) },
    { lanAddress: '192.168.50.300' }, { lanAddress: '192.168.50' }, { lanAddress: '192.168.50.0' }, { lanAddress: '192.168.050.1' },
    { presetWaitS: 1 }, { presetWaitS: 31 }, { presetWaitS: 2.5 },
    { domeRelay: true, domeBootS: 301 }, { domeRelay: true, domeBootS: Number.NaN }, { domeRelay: true, relayDo: 3 as 1 },
  ]) expect(cameraProblem({ ...ok, ...bad }), JSON.stringify(bad)).toBeTruthy()
  // 球机一直通电时不看 DO 和开机等待
  expect(cameraProblem({ ...ok, domeBootS: 301, relayDo: 3 as 1 })).toBeNull()
})

it('设置文件照约定 A：球机一直通电时不写继电器两项', () => {
  expect(DEFAULT_CAMERA).toEqual({ user: 'admin', password: '', lanAddress: '192.168.50.100', domeRelay: false, relayDo: 1, domeBootS: 90, presetWaitS: 8 })
  const s = { ...DEFAULT_CAMERA, password: PASSWORD }
  expect(cameraFile(s)).toMatch(/\}[ \t]{32}\n$/)
  expect(cameraFile(s).trimEnd()).toBe(`{"schema":"HH-CAMERA-SETTINGS-v1","user":"admin","password":${JSON.stringify(PASSWORD)},"lan_address":"192.168.50.100","dome_relay":false,"preset_wait_s":8}`)
  expect(cameraFile({ ...s, domeRelay: true, relayDo: 2, domeBootS: 120 }).trimEnd()).toBe(`{"schema":"HH-CAMERA-SETTINGS-v1","user":"admin","password":${JSON.stringify(PASSWORD)},"lan_address":"192.168.50.100","dome_relay":true,"relay_do":2,"dome_boot_s":120,"preset_wait_s":8}`)
})

it('同样的设置写两次文件也不一样：盒子算出的设置版本变了，认证锁能解；两份盒子都认', () => {
  const s = { ...DEFAULT_CAMERA, password: PASSWORD }
  const first = cameraFile(s), second = cameraFile(s)
  expect(first).not.toBe(second)
  expect(first.trimEnd()).toBe(second.trimEnd())
  // 用盒子固件自己的 load_settings 解析，打印设置版本（文件字节的 sha256 前 16 位）
  const script = [
    'import importlib.util, json, sys',
    "sys.path.insert(0, '../firmware/ed1_v2')",
    "spec = importlib.util.spec_from_file_location('camera_worker_vitest', '../firmware/ed1_v2/camera_worker.py')",
    'm = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)',
    'files = json.loads(sys.stdin.read())',
    'print(json.dumps([m.load_settings(f.encode())["version"] for f in files]))',
  ].join('\n')
  const versions = JSON.parse(execFileSync('python3', ['-c', script], { input: JSON.stringify([first, second]) }).toString()) as string[]
  expect(versions).toHaveLength(2)
  expect(versions[0]).not.toBe(versions[1])
})

it('输入不对时一个字也不往盒子写', async () => {
  const { device, serial } = await box()
  for (const bad of [{ password: '1234567' }, { lanAddress: '192.168.50.300' }, { domeRelay: true, domeBootS: 301 }]) {
    await expect(serial.writeCameraSettings({ ...DEFAULT_CAMERA, password: PASSWORD, ...bad })).rejects.toBeInstanceOf(CameraRejected)
  }
  expect(device.commands).toEqual([])
})

it('先写临时文件，在盒子上核对后改名，最后重启；盒子读到的密码逐字相同', async () => {
  const { device, serial } = await box()
  await serial.writeCameraSettings({ ...DEFAULT_CAMERA, password: PASSWORD })
  const { files, events } = await device.snapshot()
  expect(JSON.parse(unhex(files['camera_settings.json']))).toEqual({ schema: 'HH-CAMERA-SETTINGS-v1', user: 'admin', password: PASSWORD, lan_address: '192.168.50.100', dome_relay: false, preset_wait_s: 8 })
  expect(files).not.toHaveProperty(['camera_settings.tmp'])
  expect(events.map(e => e.to)).toEqual(['/camera_settings.json', 'reset'])
  const at = (pattern: RegExp) => device.commands.findIndex(c => pattern.test(c))
  const order = [at(/open\("\/camera_settings\.tmp",'wb'\)/), at(/_camera\(/), at(/machine\.reset\(\)/)]
  expect(order.every(i => i >= 0)).toBe(true)
  expect([...order].sort((a, b) => a - b)).toEqual(order)
  expect(device.commands.at(-1)).toContain('machine.reset()')
})

it('改名时断电：没有设置文件、不重启，报错里没有密码', async () => {
  const { device, serial } = await box()
  await device.set({ fault: 'power-cut-rename' })
  const error = await serial.writeCameraSettings({ ...DEFAULT_CAMERA, password: PASSWORD }).catch((e: Error) => e)
  expect(String(error)).toContain('相机设置没有确认写好')
  expect(String(error)).not.toContain(PASSWORD)
  expect((await device.snapshot()).files).not.toHaveProperty(['camera_settings.json'])
  expect(device.commands.some(c => c.includes('machine.reset()'))).toBe(false)
})
