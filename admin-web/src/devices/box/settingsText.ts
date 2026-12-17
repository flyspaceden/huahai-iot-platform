// 盒子设置没存上的原因：后端给的是技术说法，这里换成大白话。
/** 设置里有探头和登记对不上：取下、换走探头时那次设置没存上，要先补发。 */
export const RESEND_FIRST = '有设置还没发到盒子，请先到盒子页点“再发一次”。'
export const REASONS: Record<string, string> = {
  PUBLISHED_TEMPLATE_UNTRUSTED: RESEND_FIRST,
  TEMPLATE_PLATFORM_CONFLICT: '有探头的型号对不上，请联系平台。',
  TEMPLATE_NOT_PUBLISHED: '有探头的型号对不上，请联系平台。',
  BASE_BOX_WEATHER_ONLY: '装在基地上的盒子只能接气象探头，请先取下别的探头。',
  SAMPLING_INTERVAL_BELOW_PROFILE: '读得太勤，请把“多久读一次”调长。',
  BUS_CAPACITY_EXCEEDED: '读得太勤，盒子忙不过来，请改成隔久一点读一次，或把探头分到别的盒子。',
  MESSAGE_CAPACITY_EXCEEDED: '读得太勤，盒子来不及上传，请改成隔久一点读一次。',
  MODBUS_ADDRESS_CONFLICT: '同一路上已经有探头用了这个地址，请先给其中一只改地址。',
}
/** 知道怎么说的错误码；不知道就是空。 */
export const settingsReason = (code: string): string => REASONS[code] ?? ''
/** 再发一次以后还没存上的原因：错误码换成大白话，已经是中文的照说，认不出的不显示。 */
export const pendingText = (reason: string | null): string => reason ? settingsReason(reason) || (/[㐀-鿿]/.test(reason) ? reason : '') : ''
