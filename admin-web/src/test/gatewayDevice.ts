// 假盒子：真的执行安装器发出的 Python 命令（gatewayDevice.py），串口这一侧按 raw REPL 收发。
import { webcrypto } from 'node:crypto'
import { Buffer } from 'node:buffer'
import { spawn } from 'node:child_process'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { cwd } from 'node:process'
import { vi } from 'vitest'
import type { Installation } from '../gatewaySerial'

export type DeviceSnapshot = { files: Record<string, string>; events: Array<{ to: string; main_exists: boolean }>; network: string[] }
export const digest = async (s: string | Uint8Array) => Buffer.from(await webcrypto.subtle.digest('SHA-256', Buffer.from(s))).toString('hex')
export const hex = (s: string | Uint8Array) => Buffer.from(s).toString('hex')
export const unhex = (s: string) => new TextDecoder().decode(Buffer.from(s, 'hex'))

const HANDSHAKE = '\r\x03\x03\x01'

export async function fakeBox(model: 'ED1' | 'ED2' = 'ED1') {
  vi.stubGlobal('crypto', webcrypto)
  Object.defineProperty(window, 'isSecureContext', { value: true, configurable: true })
  const root = await mkdtemp(join(tmpdir(), 'gateway-serial-test-'))
  // ED2 出厂没有 main.py，只有 boot.py
  await writeFile(join(root, model === 'ED1' ? 'main.py' : 'boot.py'), model === 'ED1' ? 'old factory main\n' : '# boot\n')
  const child = spawn('python3', ['src/test/gatewayDevice.py', root, model], { cwd: cwd() })
  const waiting: Array<(v: { out: string; error: string }) => void> = []
  let pending = ''
  child.stdout.on('data', chunk => {
    pending += String(chunk)
    let end
    while ((end = pending.indexOf('\n')) >= 0) { const line = pending.slice(0, end); pending = pending.slice(end + 1); waiting.shift()?.(JSON.parse(line)) }
  })
  child.stderr.on('data', () => { /* test helper never emits private payloads */ })
  const call = (message: object) => new Promise<{ out: string; error: string }>(resolve => { waiting.push(resolve); child.stdin.write(JSON.stringify(message) + '\n') })
  const writes: Array<{ size: number; at: number }> = []
  const commands: string[] = []
  let controller!: ReadableStreamDefaultController<Uint8Array>
  let readable!: ReadableStream<Uint8Array>, writable!: WritableStream<Uint8Array>
  const emit = (s: string) => { for (let i = 0; i < s.length; i += 7) controller.enqueue(new TextEncoder().encode(s.slice(i, i + 7))) }
  const reset = () => {
    let received: number[] = []
    readable = new ReadableStream<Uint8Array>({ start(c) { controller = c } })
    writable = new WritableStream<Uint8Array>({ async write(data) {
      writes.push({ size: data.length, at: performance.now() })
      received.push(...data)
      const text = new TextDecoder().decode(Uint8Array.from(received))
      if (text === HANDSHAKE) { received = []; emit('raw REPL; CTRL-B to exit\r\n>'); return }
      if (!text.endsWith('\x04')) return
      received = []
      if (text.endsWith('\x02\x04')) return
      // 真盒子收到 Ctrl-C 只是打断正在跑的，不算命令内容
      const code = text.slice(0, -1).replace(/^\x03+/, '')
      commands.push(code)
      const response = await call({ code })
      emit('OK' + response.out + '\x04' + response.error + '\x04>')
    } })
  }
  const port = {
    open: vi.fn(async () => { reset() }), close: vi.fn(async () => undefined),
    get readable() { return readable }, get writable() { return writable },
  }
  Object.defineProperty(navigator, 'serial', { value: { requestPort: () => Promise.resolve(port) }, configurable: true })
  return {
    root, port, writes, commands,
    unplug: () => controller.error(new Error('gone')),
    snapshot: async () => JSON.parse((await call({ inspect: true })).out) as DeviceSnapshot,
    set: (state: object) => call({ state }),
    run: async (code: string) => (await call({ code })).out.trim(),
    dispose: async () => { child.stdin.end(); child.kill(); await rm(root, { recursive: true, force: true }) },
  }
}

/** lte：带换网模块的安装包，能用 4G 装。 */
export async function fakeInstallation(box: { uid: string; config?: string; lte?: boolean }): Promise<Installation> {
  const bodies: Record<string, string> = { 'main.py': 'new main\n', 'app_slots.py': 'slots', 'config_store.py': 'store', 'isrgrootx1.pem': 'public ca', 'ed1/manifest.json': '{}' }
  if (box.lte) bodies['ed1/apps/candidate/net_switch.py'] = 'switch'
  const config = box.config ?? "ONBOARDING_SESSION_ID = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'\n"
  return {
    session_id: 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa', hardware_uid: box.uid, install_nonce: 'nonce',
    manifest: { package_sha256: 'a'.repeat(64), allowed_factory_main_sha256: [await digest('old factory main\n')] },
    device_config_b64: Buffer.from(config).toString('base64'),
    files: await Promise.all(Object.entries(bodies).map(async ([path, s]) => ({ path, size: s.length, sha256: await digest(s), body_b64: btoa(s) }))),
  }
}

/** 服务端给 ED2 生成的盒子配置：真模板填好身份，WiFi 两项留空（与 gateway_onboarding_service.py 的写法相同）。 */
export function renderedConfig(template: string, mode: 'WIFI' | 'LTE' = 'WIFI') {
  const values: Record<string, string> = {
    NODE_ID: "'synthetic-node'", HARDWARE: mode === 'WIFI' ? "'ED2-V1'" : "'ED1-V2'", VENDOR_FIRMWARE: mode === 'WIFI' ? "'0.1.1'" : "'2.1.6'", NETWORK_MODE: `'${mode}'`,
    WIFI_SSID: "''", WIFI_PASSWORD: "''", MQTT_CLIENT_ID: "'synthetic-client'", MQTT_USERNAME: "'synthetic-user'",
    MQTT_PASSWORD: "'synthetic-only'", CONTROL_KEY_HEX: `'${'a'.repeat(64)}'`,
  }
  for (const [name, value] of Object.entries(values)) template = template.replace(new RegExp(`^${name}\\s*=.*$`, 'm'), () => `${name} = ${value}`)
  return template + "\nONBOARDING_SESSION_ID = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa'\n"
}
