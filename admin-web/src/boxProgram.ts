// 插 USB 给装过的 ED2 盒子换程序：核对程序文件，和在盒子上跑的脚本。
// 装进备用位置、记状态都由盒子自己的 /app_slots.py 做，这里不碰在用的程序。
import { newer } from './versions'

/** 平台给的一版程序：manifest_raw 是登记原文，指纹按它的原字节算，不能重新排版。 */
export type AppRelease = { version: string; target_hardware: string; manifest_raw: string; package_sha256: string; files: Array<{ path: string; size: number; sha256: string; content_b64: string }> }
/** NEED 要装；READY 装好了等重启；ACTIVE 已经在用这一版。 */
export type ProgramState = 'NEED' | 'READY' | 'ACTIVE'

export const PROGRAM_HARDWARE = 'ED2-V1'
/** 从这一版起盒子才会用 4G、才会自动换网。 */
export const canSwitchNetwork = (version: string | null | undefined) => !!version && !newer('2.5.0', version)

const FRESH = '盒子里还是原来的程序，能照常用。'
export const UNFINISHED = '新程序还没传完就断开了。重新插好 USB 再点一次，会接着传。'
export const INSTALL_LOST = '装新程序的时候断开了。重新插好 USB 再点一次，会接着做完。'
export const BAD_RELEASE = `下载的新程序不完整，没有装。${FRESH}请再点一次；还不行请联系平台。`
export const NO_SPACE = `盒子里的空间不够，没有装。${FRESH}请联系平台。`
export const programProblem: Record<string, string> = {
  UNKNOWN: `认不出这台盒子里负责换程序的文件，没有装。${FRESH}请联系平台。`,
  BUSY: '盒子正在试另一版程序。请让它通电运行 10 分钟再来。',
  BROKEN: '盒子里的程序记录读不出来，这里换不了，请联系平台。',
  INSUFFICIENT_SPACE: NO_SPACE,
}
export const installProblem = (code: string) => programProblem[code] ?? `新程序没有装上。${FRESH}请再点一次；还不行请联系平台（${code}）。`

/** 盒子根目录里这两个文件只认核对过的版本：别的版本断电时会不会坏，没有验证过。 */
export const KNOWN_ROOT = {
  '/app_slots.py': ['ecac56b7e3e2e236a8aef52efe6bf3a78f5b7261372d62d2ee6d31fa1d5eefda'],
  '/config_store.py': ['485a5ae0fe3eb2f94ce65136a65e5a4d043dd755ea617dbf010276d7a1a79052'],
}

export const GOING_BACK = '盒子正在换回旧程序，10 分钟后再来'

/** 只读：正在用的版本、装好等重启的版本、有没有联网设置文件。读记录的办法同 probe，不挑盒子根目录是哪一版。 */
export const PROGRAM_NOW = `import os, json, binascii, hashlib
def _now():
 top,body=0,{}
 for n in ('a','b'):
  try:
   with open('/ed1/state/records/config.'+n,'rb') as f: raw=f.read(34000)
   end=raw.find(b'\\n',12)
   if raw[:12]!=b'HHCFGSTORE1\\n' or end<0: continue
   head=json.loads(raw[12:end].decode())
   data=raw[end+1:]
   if len(data)!=head['length'] or binascii.hexlify(hashlib.sha256(data).digest()).decode()!=head['sha256']: continue
   if head['generation']>top: top,body=head['generation'],json.loads(data.decode())
  except (OSError,ValueError,KeyError,TypeError): pass
 found=False
 for p in ('/network_settings.json','/network_settings.json.tmp'):
  try:
   os.stat(p)
   found=True
  except OSError: pass
 return json.dumps([body.get('active_version'),body.get('pending_version') if body.get('pending_slot') else None,found])
`

/** 写状态写到一半断电会留下这两个临时文件；ConfigStore 见到就再也不肯写，盒子会一直重启。状态本身在另外两份正式文件里，不动。 */
export const TIDY = `import os
def _tidy(state='/ed1/state'):
 for n in ('a','b'):
  try: os.remove(state+'/records/config.'+n+'.tmp')
  except OSError: pass
`

export const PROGRAM = `${TIDY}import os, sys, json, binascii, hashlib, gc
_UP='/ed1/usb-app'
_ROOT=${JSON.stringify(KNOWN_ROOT)}
def _fp(p):
 h=hashlib.sha256()
 try:
  with open(p,'rb') as f:
   while True:
    b=f.read(1024)
    if not b: break
    h.update(b)
 except OSError: return ''
 return binascii.hexlify(h.digest()).decode()
def _drop(p):
 try: names=os.listdir(p) if os.stat(p)[0]&0x4000 else None
 except OSError: return
 if names is None: os.remove(p)
 else:
  for n in names: _drop(p+'/'+n)
  os.rmdir(p)
def _slots(base):
 for p in _ROOT:
  if _fp(p) not in _ROOT[p]: return None
  sys.modules.pop(p[1:-3],None)
 gc.collect()
 # 正在用的程序目录里也有 config_store.py，要保证用的是根目录这份
 sys.path.insert(0,'/')
 try: from app_slots import AppSlots
 finally: sys.path.pop(0)
 c={'__name__':'device_config'}
 with open('/device_config.py') as f: exec(f.read(),c)
 class Local:
  def fetch(self,path,grant=None):
   with open(base+'/'+path,'rb') as f: return f.read()
 # 默认值照 main.py
 return AppSlots(c.get('APP_ROOT','/ed1'),Local(),hardware=c.get('HARDWARE','ED1-V1'),vendor_firmware=c.get('VENDOR_FIRMWARE','1.0.0'),config_schema=c.get('CONFIG_SCHEMA','HH-CONFIG-v1'),launcher_version=c.get('LAUNCHER_VERSION','1.0.0'),manual_operator_profile=c.get('MANUAL_OPERATOR_PROFILE',False))
def _state(m,version,want):
 if m is None: return 'UNKNOWN',{}
 try: s=m.state()
 except Exception: return 'BROKEN',{}
 if s['pending_slot']: return ('READY' if (s['pending_version'],s['pending_package_sha256'])==(version,want) else 'BUSY'),s
 if not s['active_slot']: return 'BROKEN',s
 return ('ACTIVE' if (s['active_version'],s['active_package_sha256'])==(version,want) else 'NEED'),s
def _look(version,want):
 m=_slots('')
 k,s=_state(m,version,want)
 # 让它自己试完或退完之前，先清掉会卡住它的临时文件
 if k=='BUSY': _tidy(m.state_dir)
 return json.dumps([k,s.get('active_version')])
def _have(want,items):
 try:
  for n in os.listdir(_UP):
   if n!=want: _drop(_UP+'/'+n)
 except OSError: pass
 v=os.statvfs('/')
 return json.dumps([v[0]*v[3],[i for i in range(len(items)) if _fp(_UP+'/'+want+'/'+items[i][0])==items[i][1]]])
def _install(version,want):
 base=_UP+'/'+want
 m=_slots(base)
 k,s=_state(m,version,want)
 if m is not None: _tidy(m.state_dir)
 if k!='NEED': return k
 with open(base+'/manifest.json','rb') as f: raw=f.read()
 if binascii.hexlify(hashlib.sha256(raw).digest()).decode()!=want: return 'MANIFEST_MISMATCH'
 try:
  # 只清没在用的那个位置上次装到一半留下的
  _drop(m.apps_dir+'/.'+('B' if s['active_slot']=='A' else 'A')+'.staging')
  m.install(json.loads(raw.decode()),manifest_raw=raw)
 except Exception as e: return str(getattr(e,'reason_code','') or 'INSTALL_FAILED')
 k,s=_state(m,version,want)
 if k!='READY' or s['status']!='TRIAL_READY': return 'NOT_READY'
 if hasattr(os,'sync'): os.sync()
 return k
def _clean():
 try: _drop(_UP)
 except OSError: pass
`

const decode = (text: string) => Uint8Array.from(atob(text), char => char.charCodeAt(0))
const sha256 = async (bytes: Uint8Array) => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes as BufferSource))).map(value => value.toString(16).padStart(2, '0')).join('')

/** 清单和每个文件的指纹都对上才往盒子里写；第一项是清单原文。 */
export async function releaseFiles(release: AppRelease): Promise<Array<{ path: string; sha256: string; bytes: Uint8Array }>> {
  const bad = new Error(BAD_RELEASE), raw = new TextEncoder().encode(release.manifest_raw)
  if (await sha256(raw) !== release.package_sha256) throw bad
  let manifest: { version?: string; target_hardware?: string; total_size?: number; files?: Array<{ path: string; size: number; sha256: string }> }
  let files: Array<{ path: string; size: number; sha256: string; bytes: Uint8Array }>
  try {
    manifest = JSON.parse(release.manifest_raw)
    files = release.files.map(file => ({ ...file, bytes: decode(file.content_b64) }))
  } catch { throw bad }
  const listed = new Map((Array.isArray(manifest.files) ? manifest.files : []).map(file => [file.path, file]))
  if (manifest.version !== release.version || manifest.target_hardware !== PROGRAM_HARDWARE || release.target_hardware !== PROGRAM_HARDWARE
    || !files.length || listed.size !== files.length || files.length > 32 || new Set(files.map(file => file.path)).size !== files.length) throw bad
  for (const file of files) {
    const item = listed.get(file.path)
    if (!/^[A-Za-z0-9][A-Za-z0-9_.-]*(\/[A-Za-z0-9][A-Za-z0-9_.-]*)*\.py$/.test(file.path) || file.path.includes('..')
      || item?.size !== file.bytes.length || item.sha256 !== await sha256(file.bytes)) throw bad
  }
  return [{ path: 'manifest.json', sha256: release.package_sha256, bytes: raw }, ...files]
}
