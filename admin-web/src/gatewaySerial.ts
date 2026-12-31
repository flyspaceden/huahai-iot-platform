// 新盒子受控安装器：固定 REPL 命令，不提供任意脚本输入。
import { isLegacyEd1, type BoxModel } from './boxModels'
import { applyWifi, WIFI_UNUSED, wifiFailure, wifiLines, wifiProblem, WifiRejected, type Wifi, type WifiResult } from './boxWifi'
import { networkProblem, NetworkRejected, ssidHex, usesLink, type Link } from './boxNetwork'
import { BAD_RELEASE, INSTALL_LOST, installProblem, NO_SPACE, PROGRAM, PROGRAM_NOW, programProblem, TIDY, releaseFiles, UNFINISHED, type AppRelease, type ProgramState } from './boxProgram'
import { lteFailure, NETWORK_FILE, TRY_LTE, type LteResult } from './networkUsb'
import { CAMERA_SCHEMA, cameraFile, cameraProblem, CameraRejected, type CameraSettings } from './boxCamera'
/** wifi.password 留空：沿用盒子里存着的，在盒子上取。用不到 WiFi 时 wifi 是 null。 */
export type NetworkSettings = { version: number; primary: Link; backup: boolean; lteApn: string; wifi: Wifi | null }
export type DeviceProbe = { hardware: string; vendor_firmware: string; uname_machine: string; uid: string; free_bytes: number; existing_identity: boolean; main_sha256: string | null; marker: string | null; marker_corrupt: boolean; identity_session: string | null; main_size: number; slot_recovery_required: boolean; slots_initialized: boolean }
export type InstallFile = { path: string; body_b64: string; size: number; sha256: string }
export type Installation = { session_id: string; previous_session_id?: string | null; hardware_uid: string; files: InstallFile[]; device_config_b64: string; install_nonce: string; manifest: { target_hardware?: string; allowed_factory_main_sha256?: string[]; package_sha256: string; total_size?: number } }
type SerialPort = { open(options: { baudRate: number }): Promise<void>; close(): Promise<void>; readable: ReadableStream<Uint8Array>; writable: WritableStream<Uint8Array> }
type SerialApi = { requestPort(): Promise<SerialPort> }
// 盒子的串口接收缓冲小，长命令要分段发
const CHUNK_BYTES = 128, CHUNK_PAUSE_MS = 10
// 连接时总共等多久、隔多久再发一次；应答后串口要安静这么久才算回完（最多等 REPL_SETTLE_MS）
const REPL_WAIT_MS = 15000, REPL_RESEND_MS = 1000, REPL_QUIET_MS = 300, REPL_SETTLE_MS = 2000
const REPL_PROMPT = 'raw REPL; CTRL-B to exit'
const NO_SAVED_PASSWORD = '盒子里没有这个 WiFi 的密码，请填上再试'
const LOST = '和盒子断开了，请重新连接盒子。'
const NO_REPLY = '盒子没有应答，请把盒子的电源和 USB 线都拔掉，等 10 秒再接上，然后重新连接。'
/** 插上 USB 会停下盒子里的程序，线断了就没法替它重启。verb：没做完的事，如“装”。 */
export const stalledText = (verb: string) => `不接着${verb}，就给盒子断电再通电，它才会接着工作。`
const q = (s: string) => JSON.stringify(s)
const decode = (s: string) => Uint8Array.from(atob(s), c => c.charCodeAt(0))
const sha256 = async (b: Uint8Array) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', b as BufferSource))).map(x => x.toString(16).padStart(2, '0')).join('')

// ED2 的 unique_id() 被截断，不同盒子会重复，改用 WiFi 网卡地址；取法与盒子程序的 device_uid 相同。
const WIFI_UID = `import network
_w=network.WLAN(network.STA_IF)
if not _w.active(): _w.active(True)
uid=bytes(_w.config('mac'))
if len(uid)!=6 or uid==bytes(6): uid=b''`

// 先扫描再连接，只报结果。重连次数要设上限，否则密码不对时状态一直是“连接中”。
const TRY_WIFI = `import network, time
def _try(ssid, password):
 w=network.WLAN(network.STA_IF)
 def quiet(f,*a,**k):
  try: return f(*a,**k)
  except Exception: return None
 if not w.active(): w.active(True)
 quiet(w.disconnect)
 scanned=False
 for _ in range(3):
  found=quiet(w.scan)
  if found is not None:
   scanned=True
   if any([bytes(r[0])==ssid.encode() for r in found]): break
  time.sleep_ms(500)
 else:
  if not scanned: raise OSError()
  return 'NOT_FOUND'
 missing=getattr(network,'STAT_NO_AP_FOUND',None)
 rejected=[getattr(network,n,None) for n in ('STAT_WRONG_PASSWORD','STAT_HANDSHAKE_TIMEOUT')]+[204,15]
 failed=getattr(network,'STAT_CONNECT_FAIL',None)
 quiet(w.config,reconnects=2)
 try:
  w.connect(ssid,password)
  start=time.ticks_ms()
  while time.ticks_diff(time.ticks_ms(),start)<20000:
   if w.isconnected(): return 'OK'
   s=w.status()
   if s is not None:
    if s==missing: return 'NOT_FOUND'
    if s in rejected: return 'REJECTED'
    if s==failed: break
   time.sleep_ms(200)
 except OSError: pass
 finally:
  quiet(w.disconnect)
  quiet(w.config,reconnects=-1)
 return 'TIMEOUT'
`

const NETWORK_MODE = `def _mode():
 try:
  with open('/device_config.py') as f:
   for line in f:
    if line.split('=',1)[0].strip()=='NETWORK_MODE': return line.split('=',1)[1].split('#',1)[0].strip().strip(chr(34)+chr(39))
 except OSError: pass
 return ''
m=_mode()
`

// 旧文件直到最后一次改名前都不动；断电只会多留一个临时文件，下次覆盖。
const REWRITE_WIFI = `import os
def _rewrite(lines, ssid, password):
 tmp='/device_config.tmp'
 try:
  seen=[]
  with open('/device_config.py','rb') as old:
   with open(tmp,'wb') as new:
    for line in old:
     name=line.split(b'=',1)[0].strip().decode()
     if name in lines:
      seen.append(name)
      line=lines[name].encode()+b'\\n'
     new.write(line)
  if sorted(seen)!=sorted(lines): raise ValueError()
  ns={'__name__':'device_config'}
  with open(tmp) as f: exec(f.read(),ns)
  ns['validate']()
  if ns['NETWORK_MODE']!='WIFI' or ns['WIFI_SSID']!=ssid or ns['WIFI_PASSWORD']!=password: raise ValueError()
 except Exception:
  try: os.remove(tmp)
  except OSError: pass
  raise
 if hasattr(os,'sync'): os.sync()
 os.rename(tmp,'/device_config.py')
 if hasattr(os,'sync'): os.sync()
`

// 相机设置：临时文件在盒子上读回、核对指纹、能解析、schema 和键都对才改名；核对不过就删掉临时文件。
const CAMERA_TMP = '/camera_settings.tmp', CAMERA_PATH = '/camera_settings.json'
const COMMIT_CAMERA = `import os, json, binascii, hashlib
def _camera(want, keys):
 tmp=${q(CAMERA_TMP)}
 try:
  with open(tmp,'rb') as f: raw=f.read()
  if binascii.hexlify(hashlib.sha256(raw).digest()).decode()!=want: raise ValueError()
  d=json.loads(raw.decode())
  if type(d) is not dict or d.get('schema')!=${q(CAMERA_SCHEMA)} or sorted(d)!=keys: raise ValueError()
 except Exception:
  try: os.remove(tmp)
  except OSError: pass
  raise
 if hasattr(os,'sync'): os.sync()
 os.rename(tmp,${q(CAMERA_PATH)})
 if hasattr(os,'sync'): os.sync()
`

// 只取出 ONBOARDING_SESSION_ID 的值，配置的其他内容留在盒子上
const INSTALLED_SESSION = `def _session():
 try:
  with open('/device_config.py') as f:
   for line in f:
    if line.split('=',1)[0].strip()=='ONBOARDING_SESSION_ID':
     v=line.split('=',1)[1].strip().strip(chr(34)+chr(39))
     return v if len(v)==36 else ''
 except OSError: pass
 return ''
`

// 开着无线时，厂家系统的日志会混进同一个串口：要读的结果单独一行、带固定前缀，只认这一行；
// 日志还可能抢在换行之前粘在结果后面，所以结果后面再加结束标记，只取两个标记中间
const RESULT = '@@HH@@', RESULT_END = '@@END@@'
const say = (value: string) => `print(chr(10)+${q(RESULT)}+${value}+${q(RESULT_END)})`
/** 去掉整行的厂家日志，例如“W (812) wifi:…”。 */
const withoutLogs = (s: string) => s.replace(/^(?:\x1b\[[\d;]*m)?[EWIDV] \(\d+\) .*$/gm, '').trim()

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
  /** 盒子的程序被停下了，还没让它重新跑起来。 */
  private stopped = false
  private closeTask: Promise<void> | null = null
  private assertCurrent: () => void = () => {}
  /** 串口意外断开（拔线、断电）时通知页面；主动关闭不触发。 */
  onLost: (() => void) | null = null
  private constructor(private port: SerialPort) {}
  /** 串口开着、没断也没关。 */
  get connected() { return this.opened && !this.closed && !this.failure }
  static supported() { return window.isSecureContext && 'serial' in navigator }
  static async choosePort() {
    const api = (navigator as Navigator & { serial?: SerialApi }).serial
    if (!api || !window.isSecureContext) throw new Error('请在电脑上用 Chrome 或 Edge 打开后台，再连接盒子。')
    // 必须在用户点击事件内调用，不能延迟到 API 请求完成后。
    let port: SerialPort
    try { port = await api.requestPort() }
    catch (error) {
      if (error && typeof error === 'object' && 'name' in error && error.name === 'NotFoundError') {
        throw new Error('没有选串口，请重新连接，在弹出的窗口里选盒子。', { cause: error })
      }
      throw error
    }
    return new GatewaySerial(port)
  }
  // 兼容原维护调用；新接入先选择端口并验证服务端会话，再显式激活。
  static async select() { return (await GatewaySerial.choosePort()).activate() }
  async activate(assertCurrent: () => void = () => {}) {
    if (this.closed || this.activationStarted) throw new Error('和盒子断开了，请重新连接盒子。')
    this.activationStarted = true; this.assertCurrent = assertCurrent
    try {
      assertCurrent()
      await this.port.open({ baudRate: 115200 }); this.opened = true
      assertCurrent()
      if (this.closed) throw new Error('和盒子断开了，请重新连接盒子。')
      this.reader = this.port.readable.getReader(); this.writer = this.port.writable.getWriter()
      void this.receive()
      assertCurrent()
      this.replStarted = true; this.stopped = true
      await this.enterRepl()
      assertCurrent()
      return this
    } catch (e) {
      await this.close()
      // 没应答的提示里已经说了断电再接上
      if (e instanceof Error && e.message === NO_REPLY) this.stopped = false
      throw e
    }
  }
  /** 盒子可能还在启动：没等到提示就隔一会儿再发一次。 */
  private async enterRepl() {
    const end = performance.now() + REPL_WAIT_MS
    const pause = async () => {
      await new Promise(resolve => setTimeout(resolve, 20))
      if (this.closed || this.failure) throw new Error(LOST)
    }
    const answered = () => { const i = this.buffer.indexOf(REPL_PROMPT); return i >= 0 && this.buffer.includes('>', i) }
    while (!answered()) {
      if (performance.now() >= end) throw new Error(NO_REPLY)
      await this.send('\r\x03\x03\x01')
      const resend = Math.min(performance.now() + REPL_RESEND_MS, end)
      while (!answered() && performance.now() < resend) await pause()
    }
    // 发过几次就可能回来几份提示：等串口安静下来一起清掉，不留给后面的命令
    const settleEnd = performance.now() + REPL_SETTLE_MS
    let size = this.buffer.length, quietFrom = performance.now()
    while (performance.now() - quietFrom < REPL_QUIET_MS && performance.now() < settleEnd) {
      await pause()
      if (this.buffer.length !== size) { size = this.buffer.length; quietFrom = performance.now() }
    }
    this.buffer = ''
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
    if (!this.closed) this.onLost?.()
  }
  private async send(s: string) {
    const bytes = new TextEncoder().encode(s)
    for (let offset = 0; offset < bytes.length; offset += CHUNK_BYTES) {
      if (offset) await new Promise(resolve => setTimeout(resolve, CHUNK_PAUSE_MS))
      this.assertCurrent()
      if (!this.writer || this.closed) throw new Error('和盒子断开了，请重新连接盒子。')
      await this.writer.write(bytes.slice(offset, offset + CHUNK_BYTES))
    }
  }
  private async until(marker: string, timeout = 10000) {
    const end = performance.now() + timeout
    while (!this.closed && !this.failure && performance.now() < end) {
      const i = this.buffer.indexOf(marker)
      if (i >= 0) { const result = this.buffer.slice(0, i); this.buffer = this.buffer.slice(i + marker.length); return result }
      await new Promise(resolve => setTimeout(resolve, 20))
    }
    throw new Error(LOST)
  }
  private async run(code: string, timeout: number) {
    if (this.commands) throw new Error('盒子还在做上一步，请稍等再点。')
    this.commands = true
    try {
      await this.send(code + '\x04')
      await this.until('OK')
      const output = await this.until('\x04', timeout)
      const error = await this.until('\x04')
      await this.until('>')
      return { output, error }
    } finally { this.commands = false }
  }
  /** 只执行，不取结果；要从盒子读值一律用 ask()。 */
  private async execute(code: string): Promise<void> {
    const { error } = await this.run(code, 10000)
    if (withoutLogs(error)) throw new Error('盒子没有做成这一步，请重新连接盒子后再试。')
  }
  /** 执行一段用 say() 报结果的命令；say() 放在最后一句，没有那一行、或那一行没有结束标记，就是没执行完。 */
  private async ask(code: string, failed = '盒子没有做成这一步，请重新连接盒子后再试。', timeout = 10000) {
    const { output } = await this.run(code, timeout)
    const line = output.split(/[\r\n]+/).filter(l => l.startsWith(RESULT)).pop()
    const end = line?.indexOf(RESULT_END, RESULT.length) ?? -1
    if (line === undefined || end < 0) throw new Error(failed)
    return line.slice(RESULT.length, end)
  }
  /** 只读型号，不写文件、不启动网络。 */
  async identify(): Promise<string> { return this.ask('import os\n' + say('os.uname().machine')) }
  /** 盒子里记的接入会话编号；没装过或没有这一项时为 null。 */
  async installedSession(): Promise<string | null> { return (await this.ask(INSTALLED_SESSION + say('_session()'))) || null }
  async probe(model: BoxModel): Promise<DeviceProbe> {
    const raw = await this.ask(`import os, machine, json, binascii, hashlib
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
${model.uid_source === 'WIFI_MAC' ? WIFI_UID : 'uid=machine.unique_id()'}
version=u.machine.split('module V',1)[1].split(' ',1)[0] if 'module V' in u.machine else 'UNKNOWN'
${say(`json.dumps({'uname_machine':u.machine,'vendor_firmware':version,'uid':binascii.hexlify(uid).decode(),'free_bytes':v[0]*v[3],'existing_identity':_exists('/device_config.py'),'main_sha256':_hash('/main.py'),'marker':m,'marker_corrupt':bad,'identity_session':identity,'main_size':os.stat('/main.py')[6] if _exists('/main.py') else 0,'slot_recovery_required':recovery,'slots_initialized':bool(valid)})`)}`)
    let found: Omit<DeviceProbe, 'hardware'>
    try { found = JSON.parse(raw) } catch { throw new Error('盒子的检测结果没有读完整，请重新连接盒子后再试。') }
    if (!found.uid) throw new Error('读不到盒子的网卡地址，请给盒子断电重启后再试。')
    const same = model.uname_machine ? found.uname_machine === model.uname_machine : isLegacyEd1(found.uname_machine)
    return { ...found, hardware: same ? model.hardware : 'UNKNOWN', vendor_firmware: same && model.uname_machine ? model.vendor_firmware : found.vendor_firmware }
  }
  /** 盒子上这个文件的指纹，没有文件时是 'None'；_hash 由 probe 留在盒子内存里。 */
  private hashOf(path: string) { return this.ask(say(`str(_hash(${q(path)}))`)) }
  private async write(path: string, bytes: Uint8Array, wrote: (size: number) => void = () => {}) {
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
        wrote(Math.min(offset + 256, bytes.length))
      }
    } finally { if (!this.closed) await this.execute('_wf.close()') }
  }
  /** 让盒子用这组名称和密码试连一次（最多 20 秒），结束后断开。密码留空就用盒子里存着的。 */
  async tryWifi(w: Wifi): Promise<WifiResult> {
    const result = await this.ask(w.password ? TRY_WIFI + say(`_try(${q(w.ssid)},${q(w.password)})`) : NETWORK_FILE + TRY_WIFI + say(`_try(${q(w.ssid)},_saved(${q(w.ssid)}))`), '盒子没能试连 WiFi，请重新连接盒子后再试。', 60000)
    if (!['OK', 'NOT_FOUND', 'REJECTED', 'TIMEOUT'].includes(result)) throw new Error('盒子没能试连 WiFi，请重新连接盒子后再试。')
    return result as WifiResult
  }
  /** 只改盒子配置里的 WiFi 两行，改完重启盒子；身份和探头配置不动。tried：刚试通过，不再试连，也先不重启，还要接着写别的。 */
  async rewriteWifi(w: Wifi, tried = false): Promise<void> {
    const problem = wifiProblem(w)
    if (problem) throw new WifiRejected(problem)
    const mode = await this.ask(NETWORK_MODE + say("(m if m in ('LTE','WIFI') else 'NONE')"))
    if (mode === 'LTE') throw new Error('这台盒子用 4G 上网，没有 WiFi 可改。')
    if (mode !== 'WIFI') throw new Error('这台盒子还没有装过程序，请用“加盒子”安装。')
    const result = tried ? 'OK' : await this.tryWifi(w)
    if (result !== 'OK') throw new WifiRejected(wifiFailure[result])
    const lines = Object.entries(wifiLines(w)).map(([name, line]) => `${q(name)}:${q(line)}`).join(',')
    await this.ask(`${REWRITE_WIFI}_rewrite({${lines}},${q(w.ssid)},${q(w.password)})\n${say("'DONE'")}`, 'WiFi 没有确认改好，请重新连接盒子后再试。', 20000)
    if (!tried) await this.close()
  }
  /** 把相机设置写进盒子的 /camera_settings.json，写好后重启盒子；密码只经串口，不读回浏览器。 */
  async writeCameraSettings(s: CameraSettings): Promise<void> {
    const problem = cameraProblem(s)
    if (problem) throw new CameraRejected(problem)
    if (!/HaaS506-ED2/.test(await this.identify())) throw new Error('插着的不是 ED2 盒子，装不了相机。')
    const mode = await this.ask(NETWORK_MODE + say("(m if m in ('LTE','WIFI') else 'NONE')"))
    if (mode === 'NONE') throw new Error('这台盒子还没有装过程序，请用“加盒子”安装。')
    const text = cameraFile(s), bytes = new TextEncoder().encode(text)
    const keys = JSON.stringify(Object.keys(JSON.parse(text) as object).sort())
    const failed = '相机设置没有确认写好，请重新连接盒子后再试。'
    try { await this.write(CAMERA_TMP, bytes) } catch { throw new Error(failed) }
    await this.ask(`${COMMIT_CAMERA}_camera(${q(await sha256(bytes))},${keys})\n${say("'DONE'")}`, failed, 20000)
    await this.restart()
  }
  /** 让盒子用 4G 试连一次平台，试完关掉 4G。host：新盒子里还没有配置，由调用方给。 */
  async tryLte(apn: string, host?: string): Promise<LteResult> {
    const failed = '盒子没能试连 4G，请重新连接盒子后再试。'
    const result = await this.ask(`${NETWORK_FILE}${TRY_LTE}${say(`_lte(${q(apn)},${host ? q(host) : "_config()['MQTT_HOST']"})`)}`, failed, 300000)
    if (!['OK', 'NO_SIM', 'NO_SIGNAL', 'FAILED', 'TIMEOUT'].includes(result)) throw new Error(failed)
    return result as LteResult
  }
  /** 只试主用的那种网，不写文件；没试通抛 NetworkRejected。备用的由盒子重启后自己试。 */
  async tryNetwork({ primary, backup, lteApn, wifi }: Omit<NetworkSettings, 'version'>): Promise<void> {
    const problem = networkProblem({ primary, backup, lteApn, wifiSsid: wifi?.ssid ?? '', wifiPassword: wifi?.password ?? '' }, wifi && ssidHex(wifi.ssid))
    if (problem) throw new NetworkRejected(problem)
    if (!/HaaS506-ED2/.test(await this.identify())) throw new Error('插着的不是 ED2 盒子，改不了联网方式。')
    if (await this.ask(NETWORK_MODE + say("(m if m in ('LTE','WIFI') else 'NONE')")) === 'NONE') throw new Error('这台盒子还没有装过程序，请用“加盒子”安装。')
    if (wifi && !wifi.password && await this.ask(NETWORK_FILE + say(`('YES' if _saved(${q(wifi.ssid)}) else 'NO')`)) !== 'YES') throw new NetworkRejected(NO_SAVED_PASSWORD)
    if (primary === 'LTE') {
      const result = await this.tryLte(lteApn)
      if (result !== 'OK') throw new NetworkRejected(lteFailure[result])
    } else {
      const result = await this.tryWifi(wifi!)
      if (result !== 'OK') throw new NetworkRejected(wifiFailure[result])
    }
  }
  /** 主用试通后再试一次备用 WiFi，试完把无线关掉。没试通、试不了都只回 false，不拦；线断了才抛。 */
  async tryBackupWifi(w: Wifi): Promise<boolean> {
    const result = await this.tryWifi(w).catch((reason: unknown) => {
      if (!this.connected) throw reason
      return null
    })
    await this.execute('import network\nnetwork.WLAN(network.STA_IF).active(False)')
    return result === 'OK'
  }
  /**
   * 写 /network_settings.json，不试连也不重启：先调 tryNetwork，写完再调 restart（换程序时由换程序那一步重启）。
   * alsoInstalled：这个 WiFi 也写进盒子的装机配置，旧程序只认那里。
   */
  async writeNetworkSettings(settings: NetworkSettings, alsoInstalled?: Wifi): Promise<void> {
    if (alsoInstalled) {
      // 设置里记着装机 WiFi 的指纹，对不上时新程序会丢掉设置、只用装机 WiFi。
      // 先不记指纹写一遍，改好装机 WiFi 再补上：断在哪一步，新设置都还在
      await this.commitNetwork(settings, false)
      await this.rewriteWifi(alsoInstalled, true)
    }
    await this.commitNetwork(settings, true)
  }
  private async commitNetwork({ version, primary, backup, lteApn, wifi }: NetworkSettings, marked: boolean): Promise<void> {
    const text = JSON.stringify({ version, primary, backup, lte: usesLink({ primary, backup }, 'LTE') ? { apn: lteApn } : null, wifi: usesLink({ primary, backup }, 'WIFI') ? wifi : null })
    const result = await this.ask(`${NETWORK_FILE}${say(`_network(${q(text)},${q(await sha256(new TextEncoder().encode(text)))},${marked ? 'True' : 'False'})`)}`, '联网方式没有确认写好，请重新连接盒子后再试。', 20000)
    if (result === 'NO_PASSWORD') throw new NetworkRejected(NO_SAVED_PASSWORD)
    if (result !== 'DONE') throw new Error('联网方式没有确认写好，请重新连接盒子后再试。')
  }
  /** 盒子里现在的程序和联网设置。只读；读不出版本时是 null。 */
  async programNow(): Promise<{ active: string | null; pending: string | null; network: boolean }> {
    const [active, pending, network] = JSON.parse(await this.ask(PROGRAM_NOW + say('_now()'))) as [string | null, string | null, boolean]
    return { active, pending, network }
  }
  /** 只删写状态断电留下的临时文件，盒子才能接着试完或退完程序。 */
  async clearHalfRecords(): Promise<void> { await this.ask(TIDY + '_tidy()\n' + say("'DONE'")) }
  /** 盒子里现在是哪一版、这一版要不要装；换不了就抛原因。只读，正在试别的版本时会清掉卡住它的临时文件。 */
  async programState({ version, package_sha256 }: Pick<AppRelease, 'version' | 'package_sha256'>): Promise<{ state: ProgramState; active: string | null }> {
    if (!/HaaS506-ED2/.test(await this.identify())) throw new Error('插着的不是 ED2 盒子，换不了程序。')
    const [state, active] = JSON.parse(await this.ask(PROGRAM + say(`_look(${q(version)},${q(package_sha256)})`), programProblem.BROKEN, 30000)) as [string, string | null]
    if (programProblem[state]) throw new Error(programProblem[state])
    return { state: state as ProgramState, active }
  }
  /** 把新程序传到盒子的临时目录，逐个核对；断开后再来会跳过已经传好的。不动在用的程序。 */
  async copyProgram(release: AppRelease, report: (text: string) => void): Promise<void> {
    const files = await releaseFiles(release), base = '/ed1/usb-app/' + release.package_sha256
    const total = files.reduce((sum, file) => sum + file.bytes.length, 0)
    let failed = UNFINISHED
    try {
      const [free, have] = JSON.parse(await this.ask(PROGRAM + say(`_have(${q(release.package_sha256)},json.loads(${q(JSON.stringify(files.map(file => [file.path, file.sha256])))}))`), UNFINISHED, 60000)) as [number, number[]]
      const left = files.filter((_, index) => !have.includes(index))
      // 传一份，再加装的时候盒子自己要留的：两份程序、两份记录
      if (free < left.reduce((sum, file) => sum + file.bytes.length + 4096, 0) + total * 2 + 2 * 40960 + 16384) { failed = NO_SPACE; throw new Error() }
      let done = total - left.reduce((sum, file) => sum + file.bytes.length, 0)
      for (const file of left) {
        const tell = (size: number) => report(`正在传新程序 ${Math.floor((done + size) / total * 100)}%，别拔线…`)
        tell(0)
        await this.write(`${base}/${file.path}`, file.bytes, tell)
        if (await this.ask(say(`_fp(${q(`${base}/${file.path}`)})`)) !== file.sha256) throw new Error()
        done += file.bytes.length
      }
    } catch { throw new Error(failed) }
  }
  /** 用盒子自己的 AppSlots 装进备用位置。成功后下次启动就试新程序，不行盒子自己退回；不重启，由调用方调 restart。 */
  async installProgram({ version, package_sha256 }: Pick<AppRelease, 'version' | 'package_sha256'>): Promise<void> {
    const result = await this.ask(`${PROGRAM}${say(`_install(${q(version)},${q(package_sha256)})`)}`, INSTALL_LOST, 180000).catch(() => { throw new Error(INSTALL_LOST) })
    if (result === 'MANIFEST_MISMATCH') throw new Error(BAD_RELEASE)
    if (result !== 'READY' && result !== 'ACTIVE') throw new Error(installProblem(result))
    // 临时文件没清掉不影响使用，下次换程序会再清
    await this.ask(PROGRAM + "_clean()\n" + say("'DONE'"), '', 30000).catch(() => undefined)
  }
  /** 重启盒子并断开。盒子收到就重启，等不到回话：只发出去，不等结果。 */
  async restart(): Promise<void> {
    await this.send('import machine\nmachine.reset()\x04')
    this.stopped = false
    await this.close()
  }
  /** 收尾：没做完就停下时让盒子重启，接着跑它自己的程序。线断了重启不了，返回 false。 */
  async release(): Promise<boolean> {
    if (this.stopped && this.connected) {
      // 窗口关了也要重启；先打断没跑完的命令
      this.assertCurrent = () => {}
      try { await this.send('\x03\x03import machine\nmachine.reset()\x04'); this.stopped = false } catch { /* 线断了 */ }
    }
    await this.close()
    return !this.stopped
  }
  /** lteApn：这台盒子只用 4G（可以是空接入点），不用填 WiFi。 */
  async install(payload: Installation, report: (s: string) => void, { model, wifi, lteApn }: { model: BoxModel; wifi?: Wifi; lteApn?: string }) {
    const onlyLte = model.network_mode === 'WIFI' && lteApn !== undefined
    if (onlyLte && !payload.files.some(f => f.path === 'ed1/apps/candidate/net_switch.py')) throw new Error('这个安装包还不能用 4G 装，请联系平台。')
    if (model.network_mode === 'WIFI' && !onlyLte && (!wifi || wifiProblem(wifi))) throw new Error('请先填好 WiFi 名称和密码。')
    if (!/^[0-9a-f-]{36}$/.test(payload.session_id)) throw new Error('安装记录不对，请联系平台。')
    const probe = await this.probe(model)
    if (probe.slot_recovery_required) throw new Error('盒子里的程序坏了，这里装不了，请联系平台。')
    if (probe.uid !== payload.hardware_uid || probe.hardware !== model.hardware || probe.vendor_firmware !== model.vendor_firmware || (payload.manifest.target_hardware ?? model.hardware) !== model.hardware) throw new Error('插着的不是要装的这台盒子，请换回原来那台。')
    const previousValid = typeof payload.previous_session_id === 'string' && /^[0-9a-f-]{36}$/.test(payload.previous_session_id)
    const sameIdentity = probe.identity_session === payload.session_id || (previousValid && probe.identity_session === payload.previous_session_id)
    const sameMarker = probe.marker === payload.session_id || (previousValid && probe.marker === payload.previous_session_id)
    if (probe.existing_identity && !sameIdentity) throw new Error('这台盒子已经登记过，不能当新盒子装，请联系平台。')
    if (probe.marker && !sameMarker) throw new Error('这台盒子上次没装完，和这次对不上，请联系平台。')
    const files = payload.files.map(f => ({ ...f, bytes: decode(f.body_b64) }))
    if (files.length > 40 || files.reduce((n, f) => n + f.bytes.length, 0) > 393216) throw new Error('安装包有问题，没有装，请联系平台。')
    const seen = new Set<string>()
    const roots = new Set(['main.py','app_slots.py','config_store.py','isrgrootx1.pem','ed1/manifest.json'])
    for (const file of files) {
      if (!/^[A-Za-z0-9_./-]+$/.test(file.path) || file.path.startsWith('/') || file.path.split('/').some(p => p === '.' || p === '..' || !p) || seen.has(file.path) || (!roots.has(file.path) && !file.path.startsWith('ed1/support/') && !file.path.startsWith('ed1/apps/candidate/'))) throw new Error('安装包有问题，没有装，请联系平台。')
      seen.add(file.path)
      if (file.bytes.length !== file.size || await sha256(file.bytes) !== file.sha256) throw new Error('安装包有问题，没有装，请联系平台。')
    }
    const main = files.find(f => f.path === 'main.py')
    if (!main || !Array.from(roots).every(p => seen.has(p))) throw new Error('安装包有问题，没有装，请联系平台。')
    const knownMain = probe.main_sha256 === main.sha256 || (payload.manifest.allowed_factory_main_sha256 ?? []).includes(probe.main_sha256 ?? '')
    if (!probe.marker && probe.main_sha256 && !knownMain && !sameIdentity) throw new Error('盒子里有认不出的程序，没有装，请联系平台。')
    if (probe.marker_corrupt && probe.existing_identity && !sameIdentity) throw new Error('盒子里的安装记录坏了，没有装，请联系平台。')
    const staging = '/ed1/install/' + payload.session_id
    const installed = new Set<string>(), staged = new Set<string>()
    let needed = 16384
    if (!probe.slots_initialized) needed += 2 * (payload.manifest.total_size ?? 0) + 2 * 33292 + 16384
    for (const file of files) {
      if (await this.hashOf('/' + file.path) === file.sha256) installed.add(file.path)
      else if (await this.hashOf(staging + '/' + file.path) === file.sha256) staged.add(file.path)
      else needed += file.bytes.length
    }
    const delivered = decode(payload.device_config_b64)
    // 先填好 WiFi 再算指纹：读回比对的是真正写进盒子的内容
    const config = onlyLte ? applyWifi(delivered, WIFI_UNUSED) : model.network_mode === 'WIFI' && wifi ? applyWifi(delivered, wifi) : delivered, configHash = await sha256(config)
    if (!installed.has('main.py')) needed += probe.main_size
    const configInstalled = await this.hashOf('/device_config.py') === configHash
    const configStaged = await this.hashOf(staging + '/device_config.py') === configHash
    if (!configInstalled && !configStaged) needed += config.length
    if (probe.free_bytes < needed) throw new Error('盒子里的空间不够，装不下，请联系平台。')
    // 标记先写临时文件，校验后一次切换，断线不会截断原标记。
    const marker = new TextEncoder().encode(JSON.stringify({ session_id: payload.session_id, package_sha256: payload.manifest.package_sha256 }))
    const markerTemp = '/ed1/onboarding-' + payload.session_id + '.tmp'
    await this.write(markerTemp, marker)
    if (await this.hashOf(markerTemp) !== await sha256(marker)) throw new Error('写进盒子的内容不对，请重新连接盒子，再接着装。')
    await this.execute(`import os\nos.rename(${q(markerTemp)},'/ed1/onboarding.json')\nif hasattr(os,'sync'): os.sync()`)
    for (let i = 0; i < files.length; i++) {
      report(`正在安装程序 ${i + 1}/${files.length}`)
      const file = files[i]
      if (installed.has(file.path) || staged.has(file.path)) continue
      await this.write(staging + '/' + file.path, file.bytes)
      if (await this.hashOf(staging + '/' + file.path) !== file.sha256) throw new Error('写进盒子的内容不对，请重新连接盒子，再接着装。')
    }
    report('正在写入盒子的登记信息')
    if (!configInstalled && !configStaged) {
      await this.write(staging + '/device_config.py', config)
      if (await this.hashOf(staging + '/device_config.py') !== configHash) throw new Error('写进盒子的内容不对，请重新连接盒子，再接着装。')
    }
    if (!installed.has('main.py') && probe.main_sha256) {
      const backup = staging + '/original-main.py'
      if (await this.hashOf(backup) !== probe.main_sha256) {
        await this.execute(`import os
with open('/main.py','rb') as original:
 with open(${q(backup)},'wb') as saved:
  while True:
   chunk=original.read(1024)
   if not chunk: break
   saved.write(chunk)
if hasattr(os,'sync'): os.sync()`)
        if (await this.hashOf(backup) !== probe.main_sha256) throw new Error('盒子原来的程序没有备份好，请重新连接盒子，再接着装。')
      }
    }
    // 联网设置排在程序前面：断在哪一步，程序第一次启动时读到的都是这次选的。
    // 选了 WiFi 就清掉以前留下的（比如上一次选的 4G 没装完），不然盒子会照旧的来
    const lteOnly = onlyLte && { version: 1, primary: 'LTE' as const, backup: false, lteApn, wifi: null }
    if (lteOnly) await this.commitNetwork(lteOnly, false)
    else if (model.network_mode === 'WIFI') await this.execute(`import os
for p in ('/network_settings.json','/network_settings.json.tmp'):
 try: os.remove(p)
 except OSError: pass
if hasattr(os,'sync'): os.sync()`)
    // 原 main 保持在原位，所有其他文件完成后仅一次 rename 覆盖启动入口。
    for (const path of [...files.map(f => f.path).filter(p => p !== 'main.py'), 'device_config.py', 'main.py']) {
      // 配置换好了才能记下它的 WiFi 指纹：以后有人只改了装机 WiFi，盒子才认得出来
      if (lteOnly && path === 'main.py') await this.commitNetwork(lteOnly, true)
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
      try { if (resume && writer) { await writer.write(new TextEncoder().encode('\x02\x04')); if (!this.failure) this.stopped = false } } catch { /* 保留现场恢复提示 */ }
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
