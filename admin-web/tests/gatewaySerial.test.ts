import { webcrypto } from 'node:crypto'
import { spawn } from 'node:child_process'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it, vi } from 'vitest'
import { GatewaySerial } from '../src/gatewaySerial'
import type { Installation } from '../src/gatewaySerial'

const disposals: Array<() => Promise<void>> = []
afterEach(async () => { for (const close of disposals.splice(0)) await close(); vi.unstubAllGlobals() })
const digest = async (s: string) => Buffer.from(await webcrypto.subtle.digest('SHA-256', Buffer.from(s))).toString('hex')
async function device() {
  vi.stubGlobal('crypto', webcrypto)
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
  const root = await mkdtemp(join(tmpdir(), 'gateway-serial-test-'))
  await writeFile(join(root, 'main.py'), 'old factory main\n')
  const process = spawn('python3', ['src/test/gatewayDevice.py', root], { cwd: processCwd() })
  const waiting: Array<(v: { out: string; error: string }) => void> = []
  let pending = ''
  process.stdout.on('data', chunk => {
    pending += String(chunk)
    let end
    while ((end = pending.indexOf('\n')) >= 0) { const line = pending.slice(0, end); pending = pending.slice(end + 1); waiting.shift()?.(JSON.parse(line)) }
  })
  process.stderr.on('data', () => { /* test helper never emits private payloads */ })
  const call = (message: object) => new Promise<{ out: string; error: string }>(resolve => { waiting.push(resolve); process.stdin.write(JSON.stringify(message) + '\n') })
  let controller!: ReadableStreamDefaultController<Uint8Array>
  const readable = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
  const emit = (s: string) => { for (let i = 0; i < s.length; i += 7) controller.enqueue(new TextEncoder().encode(s.slice(i, i + 7))) }
  const port = { open: vi.fn(), close: vi.fn(), readable, writable: new WritableStream<Uint8Array>({ async write(data) {
    const code = new TextDecoder().decode(data)
    if (code.includes('\x01')) { emit('raw REPL; CTRL-B to exit\r\n>'); return }
    if (code === '\x02\x04') return
    const response = await call({ code: code.replace(/\x04$/, '') })
    emit('OK' + response.out + '\x04' + response.error + '\x04>')
  } }) }
  Object.defineProperty(navigator, 'serial', { value: { requestPort: () => Promise.resolve(port) }, configurable: true })
  const driver = await GatewaySerial.select()
  disposals.push(async () => { await driver.close(); process.stdin.end(); process.kill(); await rm(root, { recursive: true, force: true }) })
  const snapshot = async () => JSON.parse((await call({ inspect: true })).out) as { files: Record<string, string>; events: Array<{ to: string; main_exists: boolean }> }
  return { driver, snapshot, set: (state: object) => call({ state }), root }
}
function processCwd() { return globalThis.process.cwd() }
async function payload(): Promise<Installation> {
  const bodies: Record<string, string> = { 'main.py': 'new main\n', 'app_slots.py': 'slots', 'config_store.py': 'store', 'isrgrootx1.pem': 'public ca', 'ed1/manifest.json': '{}' }
  return { session_id: 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa', hardware_uid: 'aabbccddeeff', install_nonce: 'nonce', manifest: { package_sha256: 'a'.repeat(64), allowed_factory_main_sha256: [await digest('old factory main\n')] }, device_config_b64: btoa("ONBOARDING_SESSION_ID = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'\n"), files: await Promise.all(Object.entries(bodies).map(async ([path, s]) => ({ path, size: s.length, sha256: await digest(s), body_b64: btoa(s) }))) }
}
it('真实命令在分片 raw REPL 上安装，启动文件最后替换并保留校验过的副本', async () => {
  const d = await device(), p = await payload()
  await d.driver.install(p, vi.fn())
  const s = await d.snapshot()
  expect(s.files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
  expect(s.files[`ed1/install/${p.session_id}/original-main.py`]).toBe(Buffer.from('old factory main\n').toString('hex'))
  expect(s.events.at(-1)?.to).toBe('/main.py')
  expect(s.events.every(e => e.main_exists)).toBe(true)
})
it('标记分块写入中断保留原标记，清除故障后同会话可续装', async () => {
  const d = await device(), p = await payload()
  await d.set({ fault: 'marker-write' })
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('设备执行失败')
  const before = await d.snapshot()
  expect(before.files['ed1/onboarding.json']).toBeUndefined()
  expect(before.files['main.py']).toBe(Buffer.from('old factory main\n').toString('hex'))
  await d.set({ fault: '' })
  await d.driver.install(p, vi.fn())
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
})
it('启动文件切换前中断仍有原 main，低剩余空间重试复用已切换文件', async () => {
  const d = await device(), p = await payload()
  await d.set({ fault: 'main-switch' })
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('设备执行失败')
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('old factory main\n').toString('hex'))
  await d.set({ fault: '', free_bytes: 131072 })
  await d.driver.install(p, vi.fn())
  expect((await d.snapshot()).files['main.py']).toBe(Buffer.from('new main\n').toString('hex'))
})
it('损坏标记可以探测，哈希不符和不同设备身份在写入前拒绝', async () => {
  const d = await device(), p = await payload()
  p.files[0].sha256 = '0'.repeat(64)
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('安装包校验失败')
  expect((await d.snapshot()).events).toEqual([])
})

it('损坏标记不会让只读探测失败，已有其他身份不可覆盖', async () => {
  const d = await device(), p = await payload()
  await mkdir(join(d.root, 'ed1'))
  await writeFile(join(d.root, 'ed1/onboarding.json'), '{')
  expect((await d.driver.probe()).marker_corrupt).toBe(true)
  await writeFile(join(d.root, 'device_config.py'), "ONBOARDING_SESSION_ID = 'bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb'\n")
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('已有其他身份')
  expect((await d.snapshot()).events).toEqual([])
})

it('空旧会话不会授权覆盖既有配置或未知 main', async () => {
  const d = await device(), p = await payload()
  p.previous_session_id = null
  await writeFile(join(d.root, 'device_config.py'), "NODE_ID = 'existing-device'\n")
  await writeFile(join(d.root, 'main.py'), 'unknown existing application')
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('已有其他身份')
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
  expect((await d.driver.probe()).slot_recovery_required).toBe(true)
  await expect(d.driver.install(p, vi.fn())).rejects.toThrow('受控维护恢复')
  expect((await d.snapshot()).files['ed1/state/records/config.a']).toBe(Buffer.from(raw).toString('hex'))
})
