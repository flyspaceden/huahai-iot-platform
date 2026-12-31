// @vitest-environment jsdom
// 插 USB 换程序：假盒子里放仓库真的 app_slots.py、config_store.py，照真执行；断电后用真的启动器看盒子会起哪一版。
import { Buffer } from 'node:buffer'
import { readFileSync } from 'node:fs'
import { mkdir, readFile, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vitest'
import { KNOWN_ROOT } from '../src/boxProgram'
import { GatewaySerial } from '../src/gatewaySerial'
import { unhex } from '../src/test/gatewayDevice'
import { boots, firmware, installedBox, NEW, OTHER, sha, stage } from '../src/test/programDevice'

const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })
const PRIVATE = ['device_config.py', 'camera_settings.json', 'network_settings.json', 'ed1/state/identity/keep', 'main.py']
async function device() {
  const box = await installedBox()
  await mkdir(join(box.root, 'ed1/state/identity'), { recursive: true })
  await writeFile(join(box.root, 'camera_settings.json'), 'camera'); await writeFile(join(box.root, 'network_settings.json'), 'network'); await writeFile(join(box.root, 'ed1/state/identity/keep'), 'identity')
  const connect = async () => { const driver = await GatewaySerial.select(); disposals.unshift(() => driver.close()); return driver }
  disposals.push(box.dispose)
  const names = async () => Object.keys((await box.snapshot()).files)
  const kept = () => Promise.all(PRIVATE.map(name => readFile(join(box.root, name), 'utf8')))
  return { ...box, connect, driver: await connect(), names, kept }
}
type Driver = Awaited<ReturnType<typeof device>>['driver']
const replace = async (driver: Driver, item = NEW, report: (text: string) => void = () => {}) => {
  if ((await driver.programState(item)).state === 'NEED') await driver.copyProgram(item, report)
  await driver.installProgram(item)
}

it('只认仓库里核对过的 app_slots.py 和 config_store.py：改了这两个文件要重新核对名单', () => {
  for (const [path, known] of Object.entries(KNOWN_ROOT)) expect(known).toContain(sha(readFileSync('../firmware/ed1_v2' + path, 'utf8')))
})

it('换完是待试的新程序，身份、凭据、相机和联网设置都没动，临时文件清掉', async () => {
  const d = await device(), before = await d.kept(), said: string[] = []
  expect(await d.driver.programState(NEW)).toEqual({ state: 'NEED', active: '2.3.0-ed2' })
  await replace(d.driver, NEW, text => said.push(text))
  expect(boots(d.root)).toBe('2.5.0-ed2 TRIAL_READY')
  expect(await d.kept()).toEqual(before)
  expect((await d.names()).filter(name => name.includes('usb-app') || name.includes('staging'))).toEqual([])
  expect(said[0]).toBe('正在传新程序 0%，别拔线…')
  expect(await d.driver.programState(NEW)).toEqual({ state: 'READY', active: '2.3.0-ed2' })
  // 新程序起不来：试满 3 次，启动器自己退回旧程序
  firmware(d.root, `for _ in range(4): m.trial_boot()`)
  expect(boots(d.root)).toBe('2.3.0-ed2 ROLLED_BACK')
  await replace(d.driver)
  firmware(d.root, `m.trial_boot(); m.mark_healthy()`)
  expect((await d.driver.programState(NEW)).state).toBe('ACTIVE')
  await d.driver.installProgram(NEW)
  expect(boots(d.root)).toBe('2.5.0-ed2 HEALTHY')
}, 30000)

it('传到一半拔线：旧程序照跑，重来只传没传完的', async () => {
  const d = await device()
  await d.driver.programState(NEW)
  await d.set({ cut_after: 12 })
  await expect(d.driver.copyProgram(NEW, () => {})).rejects.toThrow('重新插好 USB 再点一次，会接着传')
  expect(boots(d.root)).toBe('2.3.0-ed2 HEALTHY')
  await d.set({ cut_after: null })
  const again = await d.connect(), from = d.commands.length
  await replace(again)
  expect(boots(d.root)).toBe('2.5.0-ed2 TRIAL_READY')
  // 清单在断电前已经传好，不再传
  expect(d.commands.slice(from).filter(code => code.includes("_wf=open") && code.includes('manifest.json'))).toHaveLength(0)
}, 30000)

it('装的每一步断电，盒子都能照常启动，再来一次能装完', async () => {
  const d = await device()
  // 先装一版再换回，两个位置都有东西：装的时候要先删掉没在用的那份
  stage(d.root, OTHER, `m.install(json.loads(raw), manifest_raw=raw); m.trial_boot(); m.mark_healthy(); import shutil; shutil.rmtree(src)`)
  let driver = d.driver, cut = 0, done = false
  await driver.copyProgram(NEW, () => {})
  for (; !done && cut < 80; cut++) {
    await d.set({ cut_after: cut })
    done = await driver.installProgram(NEW).then(() => true, (error: Error) => { expect(error.message, `第 ${cut} 步`).toMatch(/会接着做完/); return false })
    await d.set({ cut_after: null })
    const now = boots(d.root)
    expect(now, `第 ${cut} 步`).toMatch(/^2\.4\.0-ed2 HEALTHY$|^2\.5\.0-ed2 TRIAL_READY$/)
    if (now.startsWith('2.5.0')) done = true
    if (!done) driver = await d.connect()
  }
  expect(cut).toBeGreaterThan(10)
  await (await d.connect()).installProgram(NEW)
  expect(boots(d.root)).toBe('2.5.0-ed2 TRIAL_READY')
}, 120000)

it('换不了的都停在旧程序：根目录文件不认识、有别的待试版本、空间不够、内容不对', async () => {
  const d = await device()
  await d.set({ free_bytes: 90000 })
  await expect(d.driver.copyProgram(NEW, () => {})).rejects.toThrow('空间不够')
  await d.set({ free_bytes: 7800000 })
  const broken = { ...NEW, files: NEW.files.map((file, index) => index ? file : { ...file, content_b64: Buffer.from('x').toString('base64') }) }
  const from = d.commands.length
  for (const bad of [broken, { ...NEW, manifest_raw: JSON.stringify(JSON.parse(NEW.manifest_raw)) }, { ...NEW, target_hardware: 'ED1-V2' }, { ...NEW, files: NEW.files.slice(1) }]) await expect(d.driver.copyProgram(bad, () => {})).rejects.toThrow('下载的新程序不完整')
  expect(d.commands).toHaveLength(from)
  // 传好以后临时文件坏了：盒子自己核对，不装
  await d.driver.copyProgram(NEW, () => {})
  await writeFile(join(d.root, 'ed1/usb-app', NEW.package_sha256, 'net_switch.py'), 'bad!\n')
  await expect(d.driver.installProgram(NEW)).rejects.toThrow('盒子里还是原来的程序')
  expect(boots(d.root)).toBe('2.3.0-ed2 HEALTHY')
  await writeFile(join(d.root, 'app_slots.py'), readFileSync('../firmware/ed1_v2/app_slots.py', 'utf8') + '\n# 别的版本\n')
  await expect(d.driver.programState(NEW)).rejects.toThrow('认不出')
  await expect(d.driver.installProgram(NEW)).rejects.toThrow('认不出')
  await writeFile(join(d.root, 'app_slots.py'), readFileSync('../firmware/ed1_v2/app_slots.py', 'utf8'))
  await replace(d.driver, OTHER)
  await expect(d.driver.programState(NEW)).rejects.toThrow('正在试另一版程序')
  await expect(d.driver.installProgram(NEW)).rejects.toThrow('正在试另一版程序')
  expect(boots(d.root)).toBe('2.4.0-ed2 TRIAL_READY')
  expect(unhex((await d.snapshot()).files['camera_settings.json'])).toBe('camera')
}, 60000)
