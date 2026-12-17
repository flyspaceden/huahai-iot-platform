import { mkdir, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vitest'
import { GatewaySerial } from '../src/gatewaySerial'
import { legacyEd1 } from '../src/boxModels'
import { digest, fakeBox, fakeInstallation } from '../src/test/gatewayDevice'

const ed1 = legacyEd1('HaaS506-ED1 module V2.1.6 with ESP32S3')!
const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })
async function device() {
  const box = await fakeBox('ED1'), driver = await GatewaySerial.select()
  disposals.push(async () => { await driver.close(); await box.dispose() })
  return { ...box, driver }
}
const payload = () => fakeInstallation({ uid: 'aabbccddeeff' })
it('真实命令在分片 raw REPL 上安装，启动文件最后替换并保留校验过的副本', async () => {
  const d = await device(), p = await payload()
  await d.driver.install(p, vi.fn(), { model: ed1 })
  const s = await d.snapshot()
  expect(s.files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
  expect(s.files[`ed1/install/${p.session_id}/original-main.py`]).toBe(Buffer.from('old factory main\n').toString('hex'))
  expect(s.events.at(-1)?.to).toBe('/main.py')
  expect(s.events.every(e => e.main_exists)).toBe(true)
})
it('标记分块写入中断保留原标记，清除故障后同会话可续装', async () => {
  const d = await device(), p = await payload()
  await d.set({ fault: 'marker-write' })
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('盒子没有做成这一步')
  const before = await d.snapshot()
  expect(before.files['ed1/onboarding.json']).toBeUndefined()
  expect(before.files['main.py']).toBe(Buffer.from('old factory main\n').toString('hex'))
  await d.set({ fault: '' })
  await d.driver.install(p, vi.fn(), { model: ed1 })
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
})
it('启动文件切换前中断仍有原 main，低剩余空间重试复用已切换文件', async () => {
  const d = await device(), p = await payload()
  await d.set({ fault: 'main-switch' })
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('盒子没有做成这一步')
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('old factory main\n').toString('hex'))
  await d.set({ fault: '', free_bytes: 131072 })
  await d.driver.install(p, vi.fn(), { model: ed1 })
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
})
it('损坏标记可以探测，哈希不符和不同设备身份在写入前拒绝', async () => {
  const d = await device(), p = await payload()
  p.files[0].sha256 = '0'.repeat(64)
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('安装包有问题')
  expect((await d.snapshot()).events).toEqual([])
})

it('损坏标记不会让只读探测失败，已有其他身份不可覆盖', async () => {
  const d = await device(), p = await payload()
  await mkdir(join(d.root, 'ed1'))
  await writeFile(join(d.root, 'ed1/onboarding.json'), '{')
  expect((await d.driver.probe(ed1)).marker_corrupt).toBe(true)
  await writeFile(join(d.root, 'device_config.py'), "ONBOARDING_SESSION_ID = 'bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb'\n")
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('已经登记过')
  expect((await d.snapshot()).events).toEqual([])
})

it('空旧会话不会授权覆盖既有配置或未知 main', async () => {
  const d = await device(), p = await payload()
  p.previous_session_id = null
  await writeFile(join(d.root, 'device_config.py'), "NODE_ID = 'existing-device'\n")
  await writeFile(join(d.root, 'main.py'), 'unknown existing application')
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('已经登记过')
  expect((await d.snapshot()).events).toEqual([])
})
it('已失去有效应用槽的旧启动状态进入维护，保留状态文件', async () => {
  const d = await device(), p = await payload()
  const dir = join(d.root, 'ed1/state/records')
  await mkdir(dir, { recursive: true })
  const body = JSON.stringify({ status: 'EMPTY', active_slot: null, pending_slot: null })
  const header = JSON.stringify({ generation: 3, length: body.length, sha256: await digest(body) })
  const raw = 'HHCFGSTORE1\n' + header + '\n' + body
  await writeFile(join(dir, 'config.a'), raw)
  expect((await d.driver.probe(ed1)).slot_recovery_required).toBe(true)
  await expect(d.driver.install(p, vi.fn(), { model: ed1 })).rejects.toThrow('盒子里的程序坏了')
  expect((await d.snapshot()).files['ed1/state/records/config.a']).toBe(Buffer.from(raw).toString('hex'))
})
