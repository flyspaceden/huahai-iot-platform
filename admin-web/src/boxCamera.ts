// 盒子的相机设置：只从输入框经串口写进盒子的 /camera_settings.json，不进请求、存储、日志和报错文字。
export type CameraSettings = { user: string; password: string; lanAddress: string; domeRelay: boolean; relayDo: 1 | 2; domeBootS: number; presetWaitS: number }
/** 球机默认一直通电（插在交换机上取电），不经继电器。 */
export const DEFAULT_CAMERA: CameraSettings = { user: 'admin', password: '', lanAddress: '192.168.50.100', domeRelay: false, relayDo: 1, domeBootS: 90, presetWaitS: 8 }
export const CAMERA_SCHEMA = 'HH-CAMERA-SETTINGS-v1'

/** 输入不对：改好输入可以再来，不用重新填。 */
export class CameraRejected extends Error {}

const visible = (min: number, max: number) => new RegExp(`^[\\x21-\\x7e]{${min},${max}}$`)
const between = (n: number, min: number, max: number) => Number.isInteger(n) && n >= min && n <= max
/** 掩码固定 /24：主机号不能是 0 和 255；每段不带前导 0。 */
function lanAddressOk(address: string): boolean {
  const parts = address.split('.')
  if (parts.length !== 4 || parts.some(p => !/^(0|[1-9]\d{0,2})$/.test(p) || Number(p) > 255)) return false
  const last = Number(parts[3])
  return last > 0 && last < 255
}

export function cameraProblem(s: CameraSettings): string | null {
  if (!visible(1, 32).test(s.user)) return '相机用户名要 1–32 位，只能是英文、数字和符号'
  if (!visible(8, 32).test(s.password)) return '相机密码要 8–32 位，只能是英文、数字和符号'
  if (!lanAddressOk(s.lanAddress)) return '盒子网口地址不对，例如 192.168.50.100'
  if (s.domeRelay) {
    if (s.relayDo !== 1 && s.relayDo !== 2) return 'DO 通道只能选 1 或 2'
    if (!between(s.domeBootS, 0, 300)) return '开机等待要 0–300 秒的整数'
  }
  if (!between(s.presetWaitS, 2, 30)) return '预置位等待要 2–30 秒的整数'
  return null
}

/** 末尾 32 个随机的空格或制表符再加换行：JSON 不管空白，盒子照样认。 */
function trailingBlanks(): string {
  const bits = crypto.getRandomValues(new Uint32Array(1))[0]
  let out = ''
  for (let i = 0; i < 32; i++) out += (bits >>> i) & 1 ? '\t' : ' '
  return out + '\n'
}

/**
 * 约定 A 的设置文件；球机一直通电时不写 relay_do、dome_boot_s。
 * 每次写出的字节都不同（末尾空白随机）：盒子按文件字节算设置版本，同一个密码再写一次也能解开认证锁。
 */
export function cameraFile(s: CameraSettings): string {
  return JSON.stringify({
    schema: CAMERA_SCHEMA, user: s.user, password: s.password, lan_address: s.lanAddress, dome_relay: s.domeRelay,
    ...(s.domeRelay ? { relay_do: s.relayDo, dome_boot_s: s.domeBootS } : {}),
    preset_wait_s: s.presetWaitS,
  }) + trailingBlanks()
}
