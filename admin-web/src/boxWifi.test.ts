import { readFileSync } from 'node:fs'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { applyWifi, wifiName, WIFI_UNUSED, wifiProblem, type Wifi } from './boxWifi'
import { GatewaySerial } from './gatewaySerial'
import { ED1, ED2 } from './test/boxModelFixtures'
import { fakeBox, fakeInstallation, hex, renderedConfig, unhex } from './test/gatewayDevice'

const template = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'))
const bytes = (s: string) => new TextEncoder().encode(s)
const old: Wifi = { ssid: 'old-orchard', password: 'old-synthetic-1' }
const fresh: Wifi = { ssid: '果园"A\\b', password: `p'$&$1\\"~ #` }
const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })

async function box(model: 'ED1' | 'ED2' = 'ED2') {
  const device = await fakeBox(model), serial = await GatewaySerial.select()
  disposals.push(async () => { await serial.close(); await device.dispose() })
  return { device, serial }
}
/** 在假盒子上放一份配置（走命令，和真实写入同一条路）。 */
const put = (device: Awaited<ReturnType<typeof fakeBox>>, config: Uint8Array) =>
  device.run(`import binascii\nwith open('/device_config.py','wb') as f: f.write(binascii.unhexlify('${hex(config)}'))`)
const readBack = async (device: Awaited<ReturnType<typeof fakeBox>>): Promise<Wifi> => JSON.parse(await device.run(
  "import json\nns={}\nwith open('/device_config.py') as f: exec(f.read(),ns)\nns['validate']()\nprint(json.dumps({'ssid':ns['WIFI_SSID'],'password':ns['WIFI_PASSWORD']}))"))

it('名称和密码原样写成 Python 字符串，盒子执行后读回一致', async () => {
  const { device } = await box()
  for (const w of [fresh, { ssid: '塘边🐟 ', password: `'''$\`$'"\\n\\` }, { ssid: "''", password: '\\u0041\\x41--' }]) {
    expect(wifiProblem(w)).toBeNull()
    await put(device, applyWifi(bytes(template), w))
    expect(await readBack(device)).toEqual(w)
  }
})
it('模板里缺一行、重复一行或不是空值都不写', () => {
  for (const broken of [
    template.replace("WIFI_SSID = ''\n", ''), template.replace("WIFI_PASSWORD = ''\n", ''),
    template + "WIFI_SSID = ''\n", template + "WIFI_PASSWORD = 'x'\n", template.replace("WIFI_SSID = ''", "WIFI_SSID = 'x'"),
  ]) expect(() => applyWifi(bytes(broken), fresh)).toThrow('没有 WiFi 这一项')
})
it('名称 1–32 字节，密码 8–63 个英文字符；不支持没密码的 WiFi', () => {
  const ok = { ssid: 'a'.repeat(32), password: 'x'.repeat(63) }
  expect(wifiProblem(ok)).toBeNull()
  expect(wifiProblem({ ...ok, ssid: '' })).toContain('名称')
  expect(wifiProblem({ ...ok, ssid: '塘'.repeat(11) })).toContain('名称')
  for (const password of ['', '1234567', 'x'.repeat(64), '密码密码密码密码', 'tab\tinside']) expect(wifiProblem({ ...ok, password })).toContain('密码')
  // 盒子自检把这两种开头当成没填
  expect(wifiProblem({ ...ok, ssid: '填写现场' })).toBeTruthy()
})

describe('在盒子上', () => {
  it('试连分得清没搜到、密码不对、连不上；结束后断开，命令都分段发送', async () => {
    const { device, serial } = await box()
    await device.set({ wifi: fresh })
    expect(await serial.tryWifi(fresh)).toBe('OK')
    expect((await device.snapshot()).network.at(-1)).toBe('reconnects')
    expect((await device.snapshot()).network.at(-2)).toBe('disconnect')
    expect(await serial.tryWifi({ ...fresh, ssid: 'nowhere' })).toBe('NOT_FOUND')
    expect(await serial.tryWifi({ ...fresh, password: 'wrong-password' })).toBe('REJECTED')
    await device.set({ fault: 'no-ip' })
    expect(await serial.tryWifi(fresh)).toBe('TIMEOUT')
    expect(Math.max(...device.writes.map(w => w.size))).toBe(128)
    device.writes.forEach((w, i) => { if (i && device.writes[i - 1].size === 128) expect(w.at - device.writes[i - 1].at).toBeGreaterThanOrEqual(9) })
  })
  it.each([204, 15])('握手超时（状态 %i）也算密码不对或信号弱', async wrong_status => {
    const { device, serial } = await box()
    await device.set({ wifi: fresh, wrong_status })
    expect(await serial.tryWifi({ ...fresh, password: 'wrong-password' })).toBe('REJECTED')
  })
  it('扫描一直报错时说没能试连，不说没搜到', async () => {
    const { device, serial } = await box()
    await device.set({ wifi: fresh, fault: 'scan-fails' })
    await expect(serial.tryWifi(fresh)).rejects.toThrow('盒子没能试连 WiFi')
  })
  it('厂家日志混进串口时，检测、试连、安装、改 WiFi 照常', async () => {
    const { device, serial } = await box()
    await device.set({ wifi: fresh, log: true })
    expect((await serial.probe(ED2)).uid).toBe('0211223344a5')
    expect(await serial.tryWifi(fresh)).toBe('OK')
    await serial.install(await fakeInstallation({ uid: '0211223344a5', config: template }), vi.fn(), { model: ED2, wifi: fresh })
    expect(await serial.installedSession()).toBe('aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa')
    await serial.rewriteWifi(fresh)
    await device.set({ log: false })
    expect(await readBack(device)).toEqual(fresh)
  })
  it('厂家日志粘在结果后面时照样读对；没有结束标记算没执行完', async () => {
    const { device, serial } = await box()
    await device.set({ wifi: fresh, glue: true })
    expect((await serial.probe(ED2)).uid).toBe('0211223344a5')
    expect(await serial.identify()).toBe(ED2.uname_machine)
    expect(await serial.tryWifi(fresh)).toBe('OK')
    expect(await serial.tryWifi({ ...fresh, password: 'wrong-password' })).toBe('REJECTED')
    await device.set({ glue: false, cut: true })
    await expect(serial.identify()).rejects.toThrow('盒子没有做成这一步')
  })
  it.each(['ED1', 'ED2'] as const)('装 %s：每条结果后面都粘着厂家日志也装得完，写进去的文件和顺序不变', async name => {
    const { device, serial } = await box(name)
    const payload = await fakeInstallation({ uid: name === 'ED1' ? 'aabbccddeeff' : '0211223344a5', config: template })
    await device.set({ wifi: fresh, glue: true })
    await serial.install(payload, vi.fn(), name === 'ED1' ? { model: ED1 } : { model: ED2, wifi: fresh })
    const { files, events } = await device.snapshot()
    const staging = `ed1/install/${payload.session_id}`
    expect(files).toEqual({
      ...Object.fromEntries(payload.files.map(f => [f.path, hex(atob(f.body_b64))])),
      'device_config.py': hex(name === 'ED1' ? bytes(template) : applyWifi(bytes(template), fresh)),
      'ed1/onboarding.json': hex(JSON.stringify({ session_id: payload.session_id, package_sha256: payload.manifest.package_sha256 })),
      ...(name === 'ED1' ? { [`${staging}/original-main.py`]: hex('old factory main\n') } : { 'boot.py': hex('# boot\n') }),
    })
    expect(events.map(e => e.to)).toEqual(['/ed1/onboarding.json', '/app_slots.py', '/config_store.py', '/isrgrootx1.pem', '/ed1/manifest.json', '/device_config.py', '/main.py'])
  })
  it('改 WiFi 只动两行，文件内容不传回浏览器', async () => {
    const { device, serial } = await box()
    const before = applyWifi(bytes(template), old)
    await put(device, before); await device.set({ wifi: fresh })
    const received = vi.spyOn(TextDecoder.prototype, 'decode')
    await serial.rewriteWifi(fresh)
    expect(received.mock.results.map(r => String(r.value)).join('')).not.toMatch(/synthetic|MQTT/)
    const after = unhex((await device.snapshot()).files['device_config.py']).split('\n')
    const changed = new TextDecoder().decode(before).split('\n').flatMap((line, i) => (line === after[i] ? [] : [line.split(' ')[0]]))
    expect(changed).toEqual(['WIFI_SSID', 'WIFI_PASSWORD'])
    expect(await readBack(device)).toEqual(fresh)
    expect(Object.keys((await device.snapshot()).files)).not.toContain('device_config.tmp')
  })
  it.each(['power-cut-write', 'power-cut-rename'])('改 WiFi 中途断电（%s），旧文件一个字节不少', async fault => {
    const { device, serial } = await box()
    const before = applyWifi(bytes(template), old)
    await put(device, before); await device.set({ wifi: fresh, fault })
    const error = await serial.rewriteWifi(fresh).catch((e: Error) => e)
    expect(String(error)).toContain('WiFi 没有确认改好')
    expect(String(error)).not.toContain(fresh.ssid)
    expect((await device.snapshot()).files['device_config.py']).toBe(hex(before))
  })
  it('4G 盒子、没装过程序的盒子、连不上的 WiFi 都不改文件；4G 盒子不碰 network', async () => {
    const lte = await box('ED1')
    const config = renderedConfig(readFileSync('../firmware/ed1_v2/config.v2.example.py', 'utf8'), 'LTE')
    await put(lte.device, bytes(config))
    await expect(lte.serial.rewriteWifi(fresh)).rejects.toThrow('4G')
    expect((await lte.device.snapshot()).files['device_config.py']).toBe(hex(config))
    expect((await lte.device.snapshot()).network).toEqual([])
    const { device, serial } = await box()
    await expect(serial.rewriteWifi(fresh)).rejects.toThrow('还没有装过程序')
    await put(device, applyWifi(bytes(template), old))
    await expect(serial.rewriteWifi(fresh)).rejects.toThrow('没搜到这个 WiFi')
    expect(await readBack(device)).toEqual(old)
  })
  it('编号：ED2 用 WiFi 网卡地址，全零当读不到；ED1 用 unique_id，不碰 network', async () => {
    const { device, serial } = await box()
    expect(await serial.identify()).toBe(ED2.uname_machine)
    expect((await device.snapshot()).network).toEqual([])
    expect(await serial.probe(ED2)).toMatchObject({ hardware: 'ED2-V1', vendor_firmware: '0.1.1', uname_machine: ED2.uname_machine, uid: '0211223344a5', main_sha256: null })
    await device.set({ mac: '000000000000' })
    await expect(serial.probe(ED2)).rejects.toThrow('网卡地址')
    const one = await box('ED1')
    expect(await one.serial.probe(ED1)).toMatchObject({ hardware: 'ED1-V2', vendor_firmware: '2.1.6', uid: 'aabbccddeeff' })
    expect((await one.device.snapshot()).network).toEqual([])
  })
  it('ED2 装机：没有 WiFi 或拿到别的型号的包，一个文件都不写；正常装完写的是填好的配置', async () => {
    const { device, serial } = await box()
    const payload = await fakeInstallation({ uid: '0211223344a5', config: template })
    const before = (await device.snapshot()).files
    await expect(serial.install(payload, vi.fn(), { model: ED2 })).rejects.toThrow('WiFi')
    await expect(serial.install({ ...payload, manifest: { ...payload.manifest, target_hardware: 'ED1-V2' } }, vi.fn(), { model: ED2, wifi: fresh })).rejects.toThrow('插着的不是要装的这台')
    expect((await device.snapshot()).files).toEqual(before)
    await serial.install(payload, vi.fn(), { model: ED2, wifi: fresh })
    expect(await readBack(device)).toEqual(fresh)
    expect((await device.snapshot()).files['main.py']).toBe(hex('new main\n'))
  })
  it('旧安装包不能用 4G 装；先选 4G 没装完再改选 WiFi，不留 4G 设置', async () => {
    const { device, serial } = await box()
    const old = await fakeInstallation({ uid: '0211223344a5', config: template }), payload = await fakeInstallation({ uid: '0211223344a5', config: template, lte: true })
    const before = (await device.snapshot()).files
    await expect(serial.install(old, vi.fn(), { model: ED2, lteApn: '' })).rejects.toThrow('不能用 4G 装')
    expect((await device.snapshot()).files).toEqual(before)
    await serial.install(payload, vi.fn(), { model: ED2, lteApn: 'cmnet' })
    expect(await readBack(device)).toEqual(WIFI_UNUSED)
    expect(JSON.parse(unhex((await device.snapshot()).files['network_settings.json'])).current.lte).toEqual({ apn: 'cmnet' })
    await serial.install(payload, vi.fn(), { model: ED2, wifi: fresh })
    expect(await readBack(device)).toEqual(fresh)
    expect((await device.snapshot()).files['network_settings.json']).toBeUndefined()
  })
})

it('wifi name decodes chinese and tolerates bad bytes', () => {
  expect(wifiName('e69e9ce59bad2d322e3447')).toBe('果园-2.4G')
  expect(wifiName('ff41')).toBe('\uFFFDA')
  expect(wifiName(null)).toBe('')
  expect(wifiName('')).toBe('')
  expect(wifiName('abc')).toBe('')
  expect(wifiName('zz')).toBe('')
})
