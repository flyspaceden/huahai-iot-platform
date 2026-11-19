/** 拼接 className，忽略假值。 */
export function cx(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(' ')
}

/** 状态色调：严重 / 预警 / 正常 / 信息 / 中性。 */
export type Tone = 'crit' | 'warn' | 'ok' | 'info' | 'neutral'

/** 子节点是纯文字或数字时返回其文字，用于自动生成 title 全文。 */
export function plainText(node: unknown): string | undefined {
  if (typeof node === 'string') return node
  if (typeof node === 'number') return String(node)
  return undefined
}
