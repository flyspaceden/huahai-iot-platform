// 盒子的联网方式：盒子页那一行怎么说、弹窗里填的对不对。只按盒子自己报上来的说“在用什么”，不因为存过就说换好了。
import { wifiName, wifiProblem } from './boxWifi'
import { shortDateTime } from './timeText'

export type Link = 'LTE' | 'WIFI'
export type BoxNetwork = {
  support: 'READY' | 'UNSUPPORTED'
  /** 加密 WiFi 密码用的公钥（SPKI，base64）；null 时不能远程改密码。 */
  seal_key: string | null
  desired: {
    version: number; primary: Link; backup: boolean; lte_apn: string; wifi_ssid_hex: string | null; via: 'REMOTE' | 'USB'
    status: 'PENDING' | 'FETCHED' | 'APPLIED' | 'FAILED' | 'EXPIRED' | 'OVERRIDDEN'
    reason_code: string | null; can_retry: boolean; updated_at: string; updated_by_name: string | null
  } | null
  reported: {
    at: string; link: Link | null; role: 'PRIMARY' | 'BACKUP' | 'FALLBACK' | 'LEGACY'; active_version: number
    /** 4G 是 0–31，WiFi 是负数。 */
    signal: number | null
    /** 盒子里存着密码的那个 WiFi。 */
    wifi_ssid_hex: string | null
    backup_ok: boolean | null; backup_reason: string | null
    /** at 是 Unix 秒；盒子时钟不准时为 null。 */
    last_switch: { at: number | null; reason: string; from: Link; to: Link } | null
    blocked: 'CREDENTIAL_PENDING' | 'APP_TRIAL' | null
  } | null
}
export type NetworkForm = { primary: Link; backup: boolean; lteApn: string; wifiSsid: string; wifiPassword: string }
export type NetworkText = { main: string; sub: string | null; tone: 'ok' | 'wait' | 'bad' }

export const linkName: Record<Link, string> = { LTE: '4G', WIFI: 'WiFi' }
export const otherLink = (link: Link): Link => link === 'LTE' ? 'WIFI' : 'LTE'
export const usesLink = (form: Pick<NetworkForm, 'primary' | 'backup'>, link: Link) => form.primary === link || form.backup

/** 现在用哪种网：盒子报过就按它报的；没报过、或程序不支持的按型号。 */
export const linkInUse = (settings: { hardware: { network_mode: Link } | null; network?: BoxNetwork | null }): Link | undefined =>
  (settings.network?.support === 'READY' ? settings.network.reported?.link : null) ?? settings.hardware?.network_mode

/** 插 USB 时没试通、填得不对：改好输入可以再来，不用重新填。 */
export class NetworkRejected extends Error {}

const PASSWORD_REASONS = ['WIFI_AUTH_FAILED', 'WIFI_PASSWORD_MISSING', 'PASSWORD_UNREADABLE']
/** 填的正是上次密码不对、或密码已删的那个 WiFi：名称没变也不能留空，不然会接着用那份错的；返回要重填的原因。别的名称不受影响。 */
export function passwordLost({ desired, reported }: BoxNetwork, ssid: string): string | null {
  const lost: Array<string | null> = []
  if (desired?.status === 'FAILED' && PASSWORD_REASONS.includes(desired.reason_code ?? '')) lost.push(desired.wifi_ssid_hex)
  // 主用通了、备用 WiFi 因为密码没通：算换好了，但盒子里存的这份密码是错的
  if (reported?.backup_ok === false && PASSWORD_REASONS.includes(reported.backup_reason ?? '')) lost.push(reported.wifi_ssid_hex)
  if (lost.some(hex => savedSsid(ssid, hex))) return REFILL
  return desired?.status === 'EXPIRED' && savedSsid(ssid, desired.wifi_ssid_hex) ? '存的密码已过期，请重新填' : null
}

export const NETWORK_REASON: Record<string, string> = {
  WIFI_NOT_FOUND: '没搜到这个 WiFi（要 2.4G，且不能隐藏名称）',
  WIFI_AUTH_FAILED: '密码不对',
  WIFI_FAILED: '信号太弱，或路由器没回应',
  WIFI_PASSWORD_MISSING: '盒子里没有这个 WiFi 的密码，请重新填写',
  LTE_NO_SIM: '没读到 SIM 卡',
  LTE_NO_SIGNAL: '4G 没有信号',
  LTE_CONNECT_FAILED: '4G 拨号没成功，请看 SIM 卡有没有欠费或停机',
  PLATFORM_UNREACHABLE: '连上了网，但连不上平台',
  SETTINGS_INVALID: '盒子看不懂这份设置，请重新保存',
  POWER_LOST: '试到一半断电了',
  LAN_SUBNET_CLASH: '和相机网口的网段冲突',
  PASSWORD_UNREADABLE: '密码读不出来，请重新填写',
}
const because = (code: string | null) => code && NETWORK_REASON[code] ? '：' + NETWORK_REASON[code] : ''

/** 名称的 UTF-8 小写 hex，和盒子上报的写法一样。 */
export const ssidHex = (ssid: string) => Array.from(new TextEncoder().encode(ssid), byte => byte.toString(16).padStart(2, '0')).join('')
/** 填的名称就是盒子里存着密码的那个：密码可以留空。 */
export const savedSsid = (ssid: string, savedSsidHex: string | null) => !!ssid && ssidHex(ssid) === savedSsidHex?.toLowerCase()

export const REFILL = '上次这个 WiFi 没连上，请重新填密码', RENAMED = '换了 WiFi 名称，要重新填密码'
/** lost：见 passwordLost。 */
export function networkProblem(form: NetworkForm, savedSsidHex: string | null, lost: string | null = null): string | null {
  if (usesLink(form, 'LTE') && !/^[A-Za-z0-9._-]{0,100}$/.test(form.lteApn)) return '接入点只能填字母、数字和 . _ -，最多 100 个'
  if (!usesLink(form, 'WIFI')) return null
  const { wifiSsid: ssid, wifiPassword: password } = form
  if (password) return wifiProblem({ ssid, password })
  // 密码留空：先单看名称，密码用一个合规的顶替
  const problem = wifiProblem({ ssid, password: '00000000' })
  if (problem) return problem
  if (lost) return lost
  return savedSsid(ssid, savedSsidHex) ? null : savedSsidHex ? RENAMED : '请填 WiFi 密码'
}

function signalText(link: Link, signal: number | null): string {
  if (signal === null || (link === 'LTE' ? signal < 0 || signal > 31 : signal >= 0)) return ''
  const [good, fair] = link === 'LTE' ? [20, 10] : [-65, -75]
  return '，信号' + (signal >= good ? '好' : signal >= fair ? '一般' : '差')
}
/** “12:31”；不是今天的带日期。 */
function clock(seconds: number): string {
  const text = shortDateTime(new Date(seconds * 1000).toISOString()).replace(/:\d\d$/, '')
  const today = shortDateTime(new Date().toISOString()).split(' ')[0]
  return text.startsWith(today + ' ') ? text.slice(today.length + 1) : text
}
const named = (link: Link, hex: string | null) => link === 'WIFI' && wifiName(hex) ? 'WiFi：' + wifiName(hex) : linkName[link]

/** 用 USB 写进盒子的是哪一版；late：等了 10 分钟盒子还没报上来。 */
export type Written = { version: number; late: boolean }
/** 写进去的就是后台等着的这一版。 */
export const isWritten = ({ desired }: Pick<BoxNetwork, 'desired'>, written?: Written | null) => !!written && desired?.via === 'USB' && desired.version === written.version
/** 旧程序不会报联网设置有没有用上：只用 WiFi 时，看它上线报的是不是这个 WiFi。 */
export const inUseByOld = ({ support, desired }: BoxNetwork, reportedHex: string | null) => support === 'UNSUPPORTED' && desired?.via === 'USB' && desired.primary === 'WIFI' && !desired.backup && !!desired.wifi_ssid_hex && desired.wifi_ssid_hex === reportedHex

export function networkLine({ desired, reported }: BoxNetwork, online: boolean, written?: Written | null): NetworkText {
  const only = (main: string, tone: NetworkText['tone']): NetworkText => ({ main, sub: null, tone })
  if (desired?.status === 'PENDING' && isWritten({ desired }, written)) return only(written!.late ? '已写进盒子，还没联系上' : '已写进盒子，等它重启后报上来', written!.late ? 'bad' : 'wait')
  if (desired?.status === 'PENDING') return only(desired.via === 'USB' ? '等现场用 USB 写入' : !online ? '盒子离线，上线后才会取' : reported?.blocked ? '盒子正在忙别的，忙完就来取' : '等盒子来取（一般 1 分钟，最多 10 分钟）', 'wait')
  if (desired?.status === 'FETCHED') return only('盒子正在试', 'wait')
  if (desired?.status === 'FAILED') return only('没换成' + (online && reported?.link ? '，仍在用 ' + linkName[reported.link] : '') + because(desired.reason_code), 'bad')
  if (desired?.status === 'EXPIRED') return only('密码已删除，请重新填写', 'bad')
  if (desired?.status === 'OVERRIDDEN') return only('盒子没在用这份设置，请重新保存', 'bad')
  if (!reported?.link) return only('还不知道在用哪种网', 'wait')

  const { link, role, last_switch: last } = reported
  if (online && role === 'FALLBACK') return only(`${desired?.backup ? '主用和备用都' : '主用'}连不上，正在用原来的 ${linkName[link]}`, 'bad')
  if (online && role === 'BACKUP') return only(`主用 ${linkName[otherLink(link)]} 断了，正在用备用 ${linkName[link]}${last?.at && last.to === link ? `，${clock(last.at)} 换的` : ''}`, 'wait')

  const spare = desired?.backup && role === 'PRIMARY' ? otherLink(desired.primary) : null
  const sub = spare && (reported.backup_ok === false ? `备用 ${linkName[spare]} 没连上${because(reported.backup_reason)}` : '备用 ' + named(spare, desired!.wifi_ssid_hex ?? reported.wifi_ssid_hex))
  // 离线时只知道断开前的情况，不说“正在用”，旧信号也不写
  if (!online) return { main: `离线前用${role === 'BACKUP' ? '备用' : role === 'FALLBACK' ? '原来的' : ''} ${named(link, reported.wifi_ssid_hex)}`, sub, tone: 'wait' }
  return { main: named(link, reported.wifi_ssid_hex) + signalText(link, reported.signal), sub, tone: 'ok' }
}
