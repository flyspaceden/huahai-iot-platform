/** unit_type：目录里塘口在前、地块在后；旧目录没有这个字段时按塘口算。has_cameras：地块有在用的相机视角。 */
export type ScreenPondOption = { unit_id: string; code: string | null; name: string; unit_type?: 'POND' | 'FIELD'; has_cameras?: boolean }
export const isFieldUnit = (unit: ScreenPondOption | undefined) => unit?.unit_type === 'FIELD'
export const screenPondUuid = (value: unknown): value is string => typeof value === 'string' && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value)
export const pondName = (unit: ScreenPondOption) => unit.name || (isFieldUnit(unit) ? (unit.code ? '地块 ' + unit.code : '地块') : unit.code ? unit.code + '号塘' : '塘口')
type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
export function screenPondMemoKey(viewer: string, organization: string, station: string) {
  if (![viewer, organization, station].every(screenPondUuid)) return ''
  return 'huahai-screen-pond-v1:' + [viewer, organization, station].join(':')
}
export function forgetScreenPond(store: Store | null, key: string) { if (key) { try { store?.removeItem(key) } catch { /* 本地存储不可用不影响查看。 */ } } }
/** 只在完整、已重验的当前授权目录内恢复，不从本地记忆扩大范围。 */
export function restoreScreenPond(store: Store | null, key: string, units: ScreenPondOption[]): string {
  if (!key) return ''
  try {
    const raw = store?.getItem(key); if (!raw) return ''
    const memo: unknown = JSON.parse(raw)
    if (!memo || typeof memo !== 'object' || !('version' in memo) || memo.version !== 1 || !('unit_id' in memo) || !screenPondUuid(memo.unit_id) || !units.some(unit => unit.unit_id === memo.unit_id)) { forgetScreenPond(store, key); return '' }
    return memo.unit_id
  } catch { forgetScreenPond(store, key); return '' }
}
export function rememberScreenPond(store: Store | null, key: string, unit: string, units: ScreenPondOption[]) {
  if (!key || !screenPondUuid(unit) || !units.some(item => item.unit_id === unit)) return
  try { store?.setItem(key, JSON.stringify({ version: 1, unit_id: unit })) } catch { forgetScreenPond(store, key) /* 不恢复已被本次选择替代的旧记忆。 */ }
}
export function screenPondStore(): Store | null { try { return window.localStorage } catch { return null } }
