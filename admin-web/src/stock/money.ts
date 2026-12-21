// 金额和数量在接口里都是字符串；算合计时放大成整数再算，不用浮点。
import type { Money } from './stock.api'

/** 去掉人和单据常写的逗号、空格、￥；全角数字换成半角。 */
const tidy = (text: string) => text.normalize('NFKC').replace(/[\s,，¥]/g, '')

/** 放大 100 倍的整数；空、写错、超过两位小数都返回 null。 */
export function toHundredths(text: string | null | undefined): bigint | null {
  const match = /^(\d{1,10})(?:\.(\d{1,2}))?$/.exec(tidy(text ?? ''))
  return match ? BigInt(match[1]) * 100n + BigInt((match[2] ?? '').padEnd(2, '0')) : null
}
const fromHundredths = (value: bigint) => `${value / 100n}.${String(value % 100n).padStart(2, '0')}`

/** 输入框里的金额 → 接口的写法：空是 null，写错是 undefined。 */
export function readMoney(text: string): Money | undefined {
  if (!tidy(text)) return null
  const value = toHundredths(text)
  return value === null ? undefined : fromHundredths(value)
}
/** 数量：大于 0；整台的不收小数，整数部分最多 8 位。写错返回 null。 */
export function readQuantity(text: string, whole: boolean): string | null {
  const value = toHundredths(text)
  return value === null || value <= 0n || value >= 10_000_000_000n || whole && value % 100n !== 0n ? null : trimZeros(fromHundredths(value))
}
const trimZeros = (text: string) => text.includes('.') ? text.replace(/\.?0+$/, '') : text
export const quantityText = trimZeros

/** 若干行“数量 × 单价”的和：先精确相加，最后才四舍五入到分。填错或没填的行不算。 */
export function sumLines(lines: Array<{ quantity: string; unit_price: string | null }>): { total: Money; complete: boolean } {
  let sum = 0n, filled = 0
  for (const line of lines) {
    const quantity = toHundredths(line.quantity), price = toHundredths(line.unit_price)
    if (quantity === null || price === null) continue
    sum += quantity * price
    filled += 1
  }
  return { total: filled ? fromHundredths((sum + 50n) / 100n) : null, complete: filled === lines.length }
}
export function sumMoney(values: string[]): string {
  return fromHundredths(values.reduce((sum, value) => sum + (toHundredths(value) ?? 0n), 0n))
}
export const subtract = (a: string, b: string): string => {
  const rest = (toHundredths(a) ?? 0n) - (toHundredths(b) ?? 0n)
  return trimZeros(fromHundredths(rest > 0n ? rest : 0n))
}
export const smaller = (a: string, b: string): string => (toHundredths(a) ?? 0n) <= (toHundredths(b) ?? 0n) ? a : b
export const times = (a: string, b: string): string => trimZeros(sumLines([{ quantity: a, unit_price: b }]).total ?? '0.00')
export const isZero = (value: string) => !toHundredths(value)

/** 没填显示“–”。 */
export function moneyText(value: Money): string {
  const amount = toHundredths(value)
  if (amount === null) return '–'
  const [whole, cents] = fromHundredths(amount).split('.')
  return `¥${whole.replace(/\B(?=(\d{3})+$)/g, ',')}.${cents}`
}
