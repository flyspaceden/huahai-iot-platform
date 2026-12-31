// @vitest-environment jsdom
// 插 USB 改联网方式：真的执行发给盒子的命令，写出来的文件再交给盒子程序自己的 load_state 读。
import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vitest'
import { GatewaySerial, type NetworkSettings } from '../src/gatewaySerial'
import { fakeBox, renderedConfig, unhex } from '../src/test/gatewayDevice'

const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })

const OLD = { ssid: '示例果园', password: 'old-pass-01' }, NEW = { ssid: '示例 果园2', password: `q"x\\y$&$2'~` }
const template = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'))
const config = (wifi = OLD) => template.replace(/^WIFI_SSID = .*$/m, () => `WIFI_SSID = ${JSON.stringify(wifi.ssid)}`).replace(/^WIFI_PASSWORD = .*$/m, () => `WIFI_PASSWORD = ${JSON.stringify(wifi.password)}`)
async function device(wifi = OLD) {
  const box = await fakeBox('ED2')
  await writeFile(join(box.root, 'device_config.py'), config(wifi))
  const driver = await GatewaySerial.select()
  disposals.push(async () => { await driver.close(); await box.dispose() })
  const file = async (name = 'network_settings.json') => { const raw = (await box.snapshot()).files[name]; return raw === undefined ? null : JSON.parse(unhex(raw)) }
  return { ...box, driver, file }
}
/** 盒子程序自己读：load_state 的结果，和它按 /device_config.py 算的 config_mark。 */
const firmware = (root: string) => JSON.parse(execFileSync('python3', ['-c', `
import sys, json, types
sys.path.insert(0, '../firmware/ed1_v2')
import net_switch
root = sys.argv[1]
ns = {'__name__': 'device_config'}
exec(open(root + '/device_config.py').read(), ns)
print(json.dumps({'state': net_switch.load_state(root + '/network_settings.json'), 'mark': net_switch.config_wifi_mark(types.SimpleNamespace(**ns))}))
`, root], { input: '' }).toString())
const settings = (over: Partial<NetworkSettings> = {}): NetworkSettings => ({ version: 7, primary: 'LTE', backup: true, lteApn: '', wifi: NEW, ...over })
const current = (version: number, wifi = OLD) => ({ version, primary: 'WIFI', backup: false, lte: null, wifi })
const stored = (over: object = {}) => ({ schema: 'HH-NETWORK-STATE-v1', current: current(6), previous: null, trying: null, rejected: null, config_mark: null, switch_count: 3, last_switch: null, app_ok: 'x', ...over })
const save = (root: string, value: unknown, name = 'network_settings.json') => writeFile(join(root, name), typeof value === 'string' ? value : JSON.stringify(value))

it('test_try_lte_reports_no_sim_and_ok', async () => {
  const d = await device()
  expect(await d.driver.tryLte('cmnet')).toBe('OK')
  const steps = (await d.snapshot()).network
  // 照 net_link.LteLink：供电、按 1000 毫秒、打开、接入点、联网、连平台、关掉
  expect(steps.filter(step => /^(pin|key|lte|apn|dial|connect )/.test(step))).toEqual(['pin3=1', 'pin48=0', 'pin48=1', 'pin48=0', 'key 1000ms', 'lte active True', 'apn cmnet', 'dial', 'connect iot-admin.huahainongke.com:443', 'lte active False'])
  await d.set({ lte: { sim: false, signal: 22, dial: true, platform: true, on: false } })
  expect(await d.driver.tryLte('')).toBe('NO_SIM')
  await d.set({ lte: { sim: true, signal: 99, dial: true, platform: true, on: false } })
  expect(await d.driver.tryLte('')).toBe('NO_SIGNAL')
  await d.set({ lte: { sim: true, signal: 22, dial: false, platform: true, on: false } })
  expect(await d.driver.tryLte('')).toBe('FAILED')
  await d.set({ lte: { sim: true, signal: 22, dial: true, platform: false, on: false } })
  expect(await d.driver.tryLte('')).toBe('TIMEOUT')
  expect((await d.snapshot()).network.at(-1)).toBe('lte active False')
})

it('盒子正在用 4G：模块开着就不按开机脚；其实没开时照样按', async () => {
  const d = await device()
  await save(d.root, stored({ current: { ...current(6), primary: 'LTE', lte: { apn: '' } } }))
  for (const on of [true, false]) {
    await d.set({ network: [], lte: { sim: true, signal: 22, dial: true, platform: true, on } })
    expect(await d.driver.tryLte('')).toBe('OK')
    expect((await d.snapshot()).network.filter(step => step.startsWith('key'))).toHaveLength(on ? 0 : 1)
  }
})

it('4G 模块本来就开着：第一次按会关掉，再按一次能救回来', async () => {
  const d = await device()
  await d.set({ lte: { sim: true, signal: 22, dial: true, platform: true, on: true } })
  expect(await d.driver.tryLte('')).toBe('OK')
})

it('test_write_network_settings_keeps_previous_and_never_echoes_password', async () => {
  const d = await device(), reply = vi.spyOn(GatewaySerial.prototype as never as { ask: (code: string) => Promise<string> }, 'ask')
  await save(d.root, stored())
  await d.driver.writeNetworkSettings(settings())
  const { state, mark } = firmware(d.root)
  expect(state).toEqual(stored({ current: { version: 7, primary: 'LTE', backup: true, lte: { apn: '' }, wifi: NEW }, previous: current(6), config_mark: mark }))
  const answers = await Promise.all(reply.mock.results.map(result => result.value as Promise<string>))
  expect(answers.length).toBeGreaterThan(0)
  for (const answer of answers) for (const { password } of [OLD, NEW]) expect(answer).not.toContain(password)
  // 旧密码只在盒子上搬，浏览器从没拿到过，也就不会出现在命令里
  expect(d.commands.join('')).not.toContain(OLD.password)
  reply.mockRestore()
})

it('写文件和重启分开：写完还能接着下命令，重启才断开', async () => {
  const d = await device()
  await d.driver.writeNetworkSettings(settings())
  expect(await d.driver.identify()).toContain('ED2')
  await d.driver.restart()
  await vi.waitFor(async () => expect((await d.snapshot()).events.at(-1)?.to).toBe('reset'))
  expect(d.driver.connected).toBe(false)
})

it('从没设置过的盒子：previous 是空的，盒子程序照样认', async () => {
  const d = await device()
  await d.driver.writeNetworkSettings(settings({ primary: 'WIFI', backup: false }))
  const { state } = firmware(d.root)
  expect(state).toMatchObject({ current: { version: 7, primary: 'WIFI', backup: false, lte: null, wifi: NEW }, previous: null, switch_count: 0 })
})

it('密码留空：在盒子上取。先用联网设置里的，现场改过装机 WiFi 时用新的', async () => {
  const d = await device({ ssid: OLD.ssid, password: 'site-pass-9' })
  const blank = settings({ wifi: { ssid: OLD.ssid, password: '' } })
  await save(d.root, stored())
  await d.driver.writeNetworkSettings(blank)
  expect((await d.file()).current.wifi).toEqual(OLD)
  await save(d.root, stored({ config_mark: 'f'.repeat(64) }))
  await d.driver.writeNetworkSettings(blank)
  expect((await d.file()).current.wifi.password).toBe('site-pass-9')
  const before = await d.file()
  await expect(d.driver.writeNetworkSettings(settings({ wifi: { ssid: '没存过的', password: '' } }))).rejects.toThrow('盒子里没有这个 WiFi 的密码')
  expect(await d.file()).toEqual(before)
  expect(d.commands.join('')).not.toContain('site-pass-9')
})

it('旧文件坏了或不合格：不带进新文件，免得盒子连新的也不认', async () => {
  const d = await device()
  for (const bad of ['{', stored({ current: { ...current(6), primary: '5G' } }), { ...stored(), extra: 1 }]) {
    await save(d.root, bad)
    await d.driver.writeNetworkSettings(settings())
    expect(firmware(d.root).state).toMatchObject({ current: { version: 7 }, previous: null })
  }
})

it('只剩完整的临时文件时先认它，不会把唯一一份冲掉', async () => {
  const d = await device()
  await save(d.root, stored(), 'network_settings.json.tmp')
  await d.driver.writeNetworkSettings(settings())
  expect(await d.file()).toMatchObject({ current: { version: 7 }, previous: current(6) })
})

it('同样的内容重写一次：上一版还是原来那份', async () => {
  const d = await device()
  await save(d.root, stored())
  await d.driver.writeNetworkSettings(settings())
  await d.driver.writeNetworkSettings(settings({ version: 8 }))
  expect(await d.file()).toMatchObject({ current: { version: 8 }, previous: { version: 6 } })
})

it('test_power_cut_before_rename_leaves_old_file', async () => {
  const d = await device()
  await save(d.root, stored())
  await d.set({ fault: 'power-cut-rename' })
  await expect(d.driver.writeNetworkSettings(settings())).rejects.toThrow('联网方式没有确认写好')
  expect(await d.file()).toEqual(stored())
  expect(firmware(d.root).state.current.version).toBe(6)
  expect(await d.file('network_settings.json.tmp')).toBeNull()
})

it('主用的网先试通：4G 不通、WiFi 密码不对都说原因；留空时用盒子里存的试', async () => {
  const d = await device()
  await d.set({ lte: { sim: false, signal: 22, dial: true, platform: true, on: false }, wifi: OLD })
  await expect(d.driver.tryNetwork(settings())).rejects.toThrow('没读到 SIM 卡')
  await expect(d.driver.tryNetwork(settings({ primary: 'WIFI', wifi: { ssid: OLD.ssid, password: 'wrong-pass' } }))).rejects.toThrow('WiFi 密码不对')
  await d.driver.tryNetwork(settings({ primary: 'WIFI', wifi: { ssid: OLD.ssid, password: '' } }))
  await expect(d.driver.tryNetwork(settings({ wifi: { ssid: '没存过的', password: '' } }))).rejects.toThrow('盒子里没有这个 WiFi 的密码')
  expect(await d.file()).toBeNull()
})
