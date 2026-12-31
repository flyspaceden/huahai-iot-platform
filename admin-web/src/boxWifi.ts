// 盒子的 WiFi 名称和密码：填的只从输入框经串口写进盒子，不进请求、存储、日志和报错文字。盒子页显示的名称是盒子自己上报的（wifiName），密码从不显示。
export type Wifi = { ssid: string; password: string }
export type WifiResult = 'OK' | 'NOT_FOUND' | 'REJECTED' | 'TIMEOUT'
export const NO_WIFI: Wifi = { ssid: '', password: '' }
/**
 * 装机时选了 4G：盒子配置里这两行不能空着，也不能是“填写…”，不然程序不启动。
 * 名称超过 32 字节，不可能是真的 WiFi：盒子不会报这个名称，也连不上，只会接着用 4G。
 */
export const WIFI_UNUSED: Wifi = { ssid: 'no-wifi-installed-with-4g-only-placeholder', password: 'no-wifi-placeholder' }

export const wifiFailure: Record<Exclude<WifiResult, 'OK'>, string> = {
  NOT_FOUND: '没搜到这个 WiFi（要 2.4G，且不能隐藏名称）',
  REJECTED: 'WiFi 密码不对，或信号太弱',
  TIMEOUT: '没连上这个 WiFi，请检查信号后再试',
}

/** 盒子上报的 WiFi 名称（UTF-8 字节的 hex）解成文字；解不了的字节显示成 �，不报错。没有或不是成对 hex 时为空。 */
export function wifiName(hex: string | null): string {
  if (!hex || !/^([0-9a-f]{2})+$/i.test(hex)) return ''  // 单数个字符或不是 hex：当没有，不显示半截
  const bytes = Uint8Array.from(hex.match(/../g) ?? [], pair => parseInt(pair, 16))
  return new TextDecoder('utf-8').decode(bytes)
}

/** 盒子试连没成功：改好输入可以再来，不用重新填。 */
export class WifiRejected extends Error {}

export function wifiProblem({ ssid, password }: Wifi): string | null {
  const size = new TextEncoder().encode(ssid).length
  if (!size) return '请填 WiFi 名称'
  if (size > 32 || /[\p{Cc}\p{Cs}]/u.test(ssid)) return 'WiFi 名称太长或有不能用的字符'
  if (!/^[\x20-\x7e]{8,63}$/.test(password)) return 'WiFi 密码要 8–63 位，只能是英文、数字和符号'
  // 盒子配置的自检把这两种开头当成“没填”
  if ([ssid, password].some(v => v.startsWith('replace-') || v.startsWith('填写'))) return 'WiFi 名称和密码不能以“replace-”或“填写”开头'
  return null
}

/** 配置里的两行；JSON 字符串的写法在 Python 里含义相同。 */
export const wifiLines = (w: Wifi) => ({ WIFI_SSID: `WIFI_SSID = ${JSON.stringify(w.ssid)}`, WIFI_PASSWORD: `WIFI_PASSWORD = ${JSON.stringify(w.password)}` })

/** 把平台留空的两行填上；缺行、重复或不是空值都不写。 */
export function applyWifi(config: Uint8Array, w: Wifi): Uint8Array {
  let text = new TextDecoder('utf-8', { fatal: true }).decode(config)
  for (const [name, line] of Object.entries(wifiLines(w))) {
    const found = text.match(new RegExp(`^${name}[ \\t]*=.*$`, 'gm')) ?? []
    if (found.length !== 1 || found[0] !== `${name} = ''`) throw new Error('安装包里没有 WiFi 这一项，没有写入，请联系平台。')
    text = text.replace(new RegExp(`^${name} = ''$`, 'm'), () => line)
  }
  return new TextEncoder().encode(text)
}
