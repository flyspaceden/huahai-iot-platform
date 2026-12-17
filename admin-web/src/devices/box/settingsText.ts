// 盒子设置没存上的原因：后端给的是技术说法，这里换成大白话。
const REASONS: Record<string, string> = {
  BUS_CAPACITY_EXCEEDED: '读得太勤，盒子忙不过来，请改成隔久一点读一次，或把探头分到别的盒子。',
  MESSAGE_CAPACITY_EXCEEDED: '读得太勤，盒子来不及上传，请改成隔久一点读一次。',
  MODBUS_ADDRESS_CONFLICT: '同一路上已经有探头用了这个地址，请先给其中一只改地址。',
}
/** 知道怎么说的错误码；不知道就是空。 */
export const settingsReason = (code: string): string => REASONS[code] ?? ''
/** 再发一次以后还没存上的原因：错误码换成大白话，已经是中文的照说，认不出的不显示。 */
export const pendingText = (reason: string | null): string => reason ? settingsReason(reason) || (/[㐀-鿿]/.test(reason) ? reason : '') : ''
