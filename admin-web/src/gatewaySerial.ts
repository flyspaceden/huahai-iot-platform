// 新盒子受控安装器：固定 REPL 命令，不提供任意脚本输入。
export type DeviceProbe = { hardware: 'ED1-V2'; vendor_firmware: '2.1.6'; uid: string; free_bytes: number; existing_identity: boolean; main_sha256: string | null; marker: string | null; marker_corrupt: boolean; identity_session: string | null; main_size: number; slot_recovery_required: boolean; slots_initialized: boolean }
export type InstallFile = { path: string; body_b64: string; size: number; sha256: string }
export type Installation = { session_id: string; previous_session_id?: string | null; hardware_uid: string; files: InstallFile[]; device_config_b64: string; install_nonce: string; manifest: { allowed_factory_main_sha256?: string[]; package_sha256: string; total_size?: number } }
type SerialPort = { open(options: { baudRate: number }): Promise<void>; close(): Promise<void>; readable: ReadableStream<Uint8Array>; writable: WritableStream<Uint8Array> }
type SerialApi = { requestPort(): Promise<SerialPort> }
const q = (s: string) => JSON.stringify(s)
const decode = (s: string) => Uint8Array.from(atob(s), c => c.charCodeAt(0))
const sha256 = async (b: Uint8Array) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', b as BufferSource))).map(x => x.toString(16).padStart(2, '0')).join('')

export class GatewaySerial {
  private reader: ReadableStreamDefaultReader<Uint8Array> | null = null
  private writer: WritableStreamDefaultWriter<Uint8Array> | null = null
  private buffer = ''
  private failure = false
  private closed = false
  private commands = false
  private opened = false
  private replStarted = false
  private activationStarted = false
  private closeTask: Promise<void> | null = null
  private assertCurrent: () => void = () => {}
  private constructor(private port: SerialPort) {}
  static supported() { return window.isSecureContext && 'serial' in navigator }
  static async choosePort() {
    const api = (navigator as Navigator & { serial?: SerialApi }).serial
    if (!api || !window.isSecureContext) throw new Error('请在桌面 Chrome 的安全页面中连接盒子。')
    // 必须在用户点击事件内调用，不能延迟到 API 请求完成后。
    let port: SerialPort
    try { port = await api.requestPort() }
    catch (error) {
      if (error && typeof error === 'object' && 'name' in error && error.name === 'NotFoundError') {
        throw new Error('浏览器没有返回已选串口，盒子检测尚未开始。请重新点击，在设备选择窗口中选中盒子的串口后点“连接”；若没有窗口或列表为空，请保留本次档案，先核对电脑的串口识别情况。', { cause: error })
      }
      throw error
    }
    return new GatewaySerial(port)
  }
  // 兼容原维护调用；新接入先选择端口并验证服务端会话，再显式激活。
  static async select() { return (await GatewaySerial.choosePort()).activate() }
  async activate(assertCurrent: () => void = () => {}) {
    if (this.closed || this.activationStarted) throw new Error('串口连接已失效，请重新选择盒子。')
    this.activationStarted = true; this.assertCurrent = assertCurrent
    try {
      assertCurrent()
      await this.port.open({ baudRate: 115200 }); this.opened = true
      assertCurrent()
      if (this.closed) throw new Error('串口连接已关闭。')
      this.reader = this.port.readable.getReader(); this.writer = this.port.writable.getWriter()
      void this.receive()
      assertCurrent()
      this.replStarted = true
      await this.send('\r\x03\x03\x01')
      await this.until('raw REPL; CTRL-B to exit', 5000)
      await this.until('>', 5000)
      assertCurrent()
      return this
    } catch (e) { await this.close(); throw e }
  }
  private async receive() {
    try {
      while (!this.closed && this.reader) {
        const r = await this.reader.read()
        if (r.done) break
        this.buffer += new TextDecoder().decode(r.value)
        if (this.buffer.length > 131072) throw new Error('SERIAL_FRAME_TOO_LARGE')
      }
    } catch { this.failure = true }
    this.failure = true
  }
  private async send(s: string) {
    this.assertCurrent()
    if (!this.writer || this.closed) throw new Error('串口连接已关闭。')
    await this.writer.write(new TextEncoder().encode(s))
  }
  private async until(marker: string, timeout = 10000) {
    const end = performance.now() + timeout
    while (!this.closed && !this.failure && performance.now() < end) {
      const i = this.buffer.indexOf(marker)
      if (i >= 0) { const result = this.buffer.slice(0, i); this.buffer = this.buffer.slice(i + marker.length); return result }
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    throw new Error('设备响应超时或连接中断，请重新选择盒子后继续。')
  }
  private async execute(code: string) {
    if (this.commands) throw new Error('串口正在执行上一项操作。')
    this.commands = true
    try {
      await this.send(code + '\x04')
      await this.until('OK')
      const output = await this.until('\x04')
      const error = await this.until('\x04')
      await this.until('>')
      if (error.trim()) throw new Error('设备执行失败，安装尚未确认完成。')
      return output.trim()
    } finally { this.commands = false }
  }
  async probe(): Promise<DeviceProbe> {
    const raw = await this.execute(`import os, machine, json, binascii, hashlib
u=os.uname()
def _exists(p):
 try: os.stat(p); return True
 except OSError: return False
def _hash(p):
 if not _exists(p): return None
 h=hashlib.sha256()
 with open(p,'rb') as f:
  while True:
   b=f.read(1024)
   if not b: break
   h.update(b)
 return binascii.hexlify(h.digest()).decode()
m=None
bad=False
if _exists('/ed1/onboarding.json'):
 try:
  with open('/ed1/onboarding.json') as f: document=json.load(f)
  if type(document) is not dict or type(document.get('session_id')) is not str: bad=True
  else: m=document['session_id']
 except (ValueError,OSError): bad=True
identity=None
if _exists('/device_config.py'):
 with open('/device_config.py') as f:
  for line in f:
   if line.startswith('ONBOARDING_SESSION_ID = '): identity=line.split('=',1)[1].strip().strip(chr(34)+chr(39))
valid=[]
records=False
for path in ('/ed1/state/records/config.a','/ed1/state/records/config.b'):
 if not _exists(path): continue
 records=True
 try:
  with open(path,'rb') as f: raw=f.read(34000)
  if not raw.startswith(b'HHCFGSTORE1\\n'): continue
  end=raw.find(b'\\n',11)
  header=json.loads(raw[11:end])
  payload=raw[end+1:]
  if len(payload)!=header['length'] or binascii.hexlify(hashlib.sha256(payload).digest()).decode()!=header['sha256']: continue
  body=json.loads(payload)
  if type(body) is dict and type(header['generation']) is int: valid.append((header['generation'],body))
 except (ValueError,OSError,KeyError,TypeError): pass
recovery=records and not valid
if valid:
 generation,body=sorted(valid,key=lambda v:v[0])[-1]
 recovery=body.get('status')=='RECOVERY_REQUIRED' or (generation>0 and body.get('active_slot') is None and body.get('pending_slot') is None)
v=os.statvfs('/')
version=u.machine.split('module V',1)[1].split(' ',1)[0] if 'module V' in u.machine else 'UNKNOWN'
print(json.dumps({'hardware':'ED1-V2' if u.machine.startswith('HaaS506-ED1 module V2.') and 'ESP32S3' in u.machine else 'UNKNOWN','vendor_firmware':version,'uid':binascii.hexlify(machine.unique_id()).decode(),'free_bytes':v[0]*v[3],'existing_identity':_exists('/device_config.py'),'main_sha256':_hash('/main.py'),'marker':m,'marker_corrupt':bad,'identity_session':identity,'main_size':os.stat('/main.py')[6] if _exists('/main.py') else 0,'slot_recovery_required':recovery,'slots_initialized':bool(valid)}))`)
    return JSON.parse(raw) as DeviceProbe
  }
  private async write(path: string, bytes: Uint8Array) {
    const parts = path.split('/').slice(1, -1)
    let prefix = ''
    for (const part of parts) {
      prefix += '/' + part
      await this.execute(`import os\ntry: os.mkdir(${q(prefix)})\nexcept OSError: pass`)
    }
    await this.execute(`_wf=open(${q(path)},'wb')`)
    try {
      for (let offset = 0; offset < bytes.length; offset += 256) {
        const hex = Array.from(bytes.slice(offset, offset + 256)).map(v => v.toString(16).padStart(2, '0')).join('')
        await this.execute(`import binascii\n_wf.write(binascii.unhexlify(${q(hex)}))`)
      }
    } finally { if (!this.closed) await this.execute('_wf.close()') }
  }
  async install(payload: Installation, report: (s: string) => void) {
    if (!/^[0-9a-f-]{36}$/.test(payload.session_id)) throw new Error('安装会话无效。')
    const probe = await this.probe()
    if (probe.slot_recovery_required) throw new Error('设备应用槽需要受控维护恢复，自动安装已暂停；队列与状态会保留。')
    if (probe.uid !== payload.hardware_uid || probe.hardware !== 'ED1-V2' || probe.vendor_firmware !== '2.1.6') throw new Error('当前串口盒子与本次安装不一致。')
    const previousValid = typeof payload.previous_session_id === 'string' && /^[0-9a-f-]{36}$/.test(payload.previous_session_id)
    const sameIdentity = probe.identity_session === payload.session_id || (previousValid && probe.identity_session === payload.previous_session_id)
    const sameMarker = probe.marker === payload.session_id || (previousValid && probe.marker === payload.previous_session_id)
    if (probe.existing_identity && !sameIdentity) throw new Error('盒子已有其他身份，请使用维护流程。')
    if (probe.marker && !sameMarker) throw new Error('盒子存在其他未完成安装。')
    const files = payload.files.map(f => ({ ...f, bytes: decode(f.body_b64) }))
    if (files.length > 40 || files.reduce((n, f) => n + f.bytes.length, 0) > 393216) throw new Error('安装包大小无效。')
    const seen = new Set<string>()
    const roots = new Set(['main.py','app_slots.py','config_store.py','isrgrootx1.pem','ed1/manifest.json'])
    for (const file of files) {
      if (!/^[A-Za-z0-9_./-]+$/.test(file.path) || file.path.startsWith('/') || file.path.split('/').some(p => p === '.' || p === '..' || !p) || seen.has(file.path) || (!roots.has(file.path) && !file.path.startsWith('ed1/support/') && !file.path.startsWith('ed1/apps/candidate/'))) throw new Error('安装文件路径无效。')
      seen.add(file.path)
      if (file.bytes.length !== file.size || await sha256(file.bytes) !== file.sha256) throw new Error('安装包校验失败。')
    }
    const main = files.find(f => f.path === 'main.py')
    if (!main || !Array.from(roots).every(p => seen.has(p))) throw new Error('安装包缺少必要文件。')
    const knownMain = probe.main_sha256 === main.sha256 || (payload.manifest.allowed_factory_main_sha256 ?? []).includes(probe.main_sha256 ?? '')
    if (!probe.marker && probe.main_sha256 && !knownMain && !sameIdentity) throw new Error('已有启动程序尚未核验，自动安装已停止。')
    if (probe.marker_corrupt && probe.existing_identity && !sameIdentity) throw new Error('安装标记损坏且身份不匹配，需受控恢复。')
    const staging = '/ed1/install/' + payload.session_id
    const installed = new Set<string>(), staged = new Set<string>()
    let needed = 16384
    if (!probe.slots_initialized) needed += 2 * (payload.manifest.total_size ?? 0) + 2 * 33292 + 16384
    for (const file of files) {
      if (await this.execute(`print(_hash(${q('/' + file.path)}))`) === file.sha256) installed.add(file.path)
      else if (await this.execute(`print(_hash(${q(staging + '/' + file.path)}))`) === file.sha256) staged.add(file.path)
      else needed += file.bytes.length
    }
    const config = decode(payload.device_config_b64), configHash = await sha256(config)
    if (!installed.has('main.py')) needed += probe.main_size
    const configInstalled = await this.execute(`print(_hash('/device_config.py'))`) === configHash
    const configStaged = await this.execute(`print(_hash(${q(staging + '/device_config.py')}))`) === configHash
    if (!configInstalled && !configStaged) needed += config.length
    if (probe.free_bytes < needed) throw new Error('恢复安装所需空间不足，请保留设备状态。')
    // 标记先写临时文件，校验后一次切换，断线不会截断原标记。
    const marker = new TextEncoder().encode(JSON.stringify({ session_id: payload.session_id, package_sha256: payload.manifest.package_sha256 }))
    const markerTemp = '/ed1/onboarding-' + payload.session_id + '.tmp'
    await this.write(markerTemp, marker)
    if (await this.execute(`print(_hash(${q(markerTemp)}))`) !== await sha256(marker)) throw new Error('安装标记读回失败。')
    await this.execute(`import os\nos.rename(${q(markerTemp)},'/ed1/onboarding.json')\nif hasattr(os,'sync'): os.sync()`)
    for (let i = 0; i < files.length; i++) {
      report(`正在安装程序 ${i + 1}/${files.length}`)
      const file = files[i]
      if (installed.has(file.path) || staged.has(file.path)) continue
      await this.write(staging + '/' + file.path, file.bytes)
      if (await this.execute(`print(_hash(${q(staging + '/' + file.path)}))`) !== file.sha256) throw new Error('设备读回校验失败，请保留本次安装会话重试。')
    }
    report('正在写入设备独立身份')
    if (!configInstalled && !configStaged) {
      await this.write(staging + '/device_config.py', config)
      if (await this.execute(`print(_hash(${q(staging + '/device_config.py')}))`) !== configHash) throw new Error('设备身份读回校验失败。')
    }
    if (!installed.has('main.py') && probe.main_sha256) {
      const backup = staging + '/original-main.py'
      if (await this.execute(`print(_hash(${q(backup)}))`) !== probe.main_sha256) {
        await this.execute(`import os
with open('/main.py','rb') as original:
 with open(${q(backup)},'wb') as saved:
  while True:
   chunk=original.read(1024)
   if not chunk: break
   saved.write(chunk)
if hasattr(os,'sync'): os.sync()`)
        if (await this.execute(`print(_hash(${q(backup)}))`) !== probe.main_sha256) throw new Error('原启动程序备份校验失败。')
      }
    }
    // 原 main 保持在原位，所有其他文件完成后仅一次 rename 覆盖启动入口。
    for (const path of [...files.map(f => f.path).filter(p => p !== 'main.py'), 'device_config.py', 'main.py']) {
      if (installed.has(path) || (path === 'device_config.py' && configInstalled)) continue
      const dest = '/' + path
      await this.execute(`import os
p=${q(dest)}
parts=p.split('/')[1:-1]
x=''
for part in parts:
 x+='/'+part
 try: os.mkdir(x)
 except OSError: pass
os.rename(${q(staging + '/' + path)},p)
if hasattr(os,'sync'): os.sync()`)
    }
    report('程序已写入，等待平台确认盒子上线')
  }
  async close() {
    this.closed = true
    if (this.closeTask) return this.closeTask
    if (!this.opened && !this.reader && !this.writer) { this.buffer = ''; return }
    // stop、离页和失败收尾共用一次清理。open晚返回时会再次设置opened，仍可纯关闭。
    const task = Promise.resolve().then(async () => {
      const reader = this.reader, writer = this.writer, opened = this.opened, resume = this.replStarted
      this.reader = null; this.writer = null; this.opened = false; this.replStarted = false
      try { if (resume && writer) await writer.write(new TextEncoder().encode('\x02\x04')) } catch { /* 保留现场恢复提示 */ }
      try { await reader?.cancel() } catch { /* 已断开 */ }
      try { reader?.releaseLock() } catch { /* 已释放 */ }
      try { writer?.releaseLock() } catch { /* 已释放 */ }
      try { if (opened) await this.port.close() } catch { /* 已断开 */ }
      this.buffer = ''
    })
    this.closeTask = task
    try { await task } finally { if (this.closeTask === task) this.closeTask = null }
  }
}
