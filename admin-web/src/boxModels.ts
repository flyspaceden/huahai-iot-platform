// 盒子型号：名单由安装包列表接口带回（数据库的核对名单），网页不写死型号、剩余空间和自报字符串。
export type BoxModel = {
  hardware: string; vendor_firmware: string; display_name: string; network_mode: 'LTE' | 'WIFI'
  uid_source: 'UNIQUE_ID' | 'WIFI_MAC'; bus_ids: string[]
  /** 盒子自报的 os.uname().machine 原文；空字符串表示按原来的 ED1 判断认出、不在名单里。 */
  uname_machine: string
  min_free_bytes: number
}

export const UNREVIEWED_BOX = '这台盒子的型号或厂家固件还没有核对过，不能自动安装'

/** 4G 和 WiFi 都能用：装的时候选一种。 */
export const choosesLink = (model: BoxModel) => model.hardware === 'ED2-V1'

/** 整串相等才算对上。 */
export function matchModel(unameMachine: string, models: BoxModel[]): BoxModel | null {
  return (unameMachine && models.find(m => m.uname_machine === unameMachine)) || null
}

export const isLegacyEd1 = (unameMachine: string) => unameMachine.startsWith('HaaS506-ED1 module V2.') && unameMachine.includes('ESP32S3')

/** 名单里没有、但满足改动前 ED1 判断的盒子：按原流程走，避免字符串细微差别让 ED1 装不了。 */
export function legacyEd1(unameMachine: string): BoxModel | null {
  return isLegacyEd1(unameMachine)
    ? { hardware: 'ED1-V2', vendor_firmware: '2.1.6', display_name: 'ED1 V2', network_mode: 'LTE', uid_source: 'UNIQUE_ID', bus_ids: ['rs485-1'], uname_machine: '', min_free_bytes: 0 }
    : null
}

/** 只留和这台盒子同型号、同厂家固件的安装包。 */
export function bundlesFor<T extends Pick<BoxModel, 'hardware' | 'vendor_firmware'>>(model: BoxModel, bundles: T[]): T[] {
  return bundles.filter(b => b.hardware === model.hardware && b.vendor_firmware === model.vendor_firmware)
}
