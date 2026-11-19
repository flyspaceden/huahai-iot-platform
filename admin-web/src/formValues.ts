import Identifier from './Identifier'
export const dateFieldNames = new Set(['calibrated_at', 'valid_from', 'valid_until', 'due_at', 'planned_started_at', 'sampled_at', 'time_from', 'time_to', 'expires_at'])

/** datetime-local represents the operator's browser timezone, never implicit UTC. */
export function localInputToIso(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  return Number.isFinite(date.getTime()) ? date.toISOString() : ''
}
export function isoToLocalInput(value: string): string {
  if (!value) return ''
  const date = new Date(value)
  if (!Number.isFinite(date.getTime())) return ''
  return new Date(date.getTime() - date.getTimezoneOffset() * 60_000).toISOString().slice(0, 16)
}

/** 读取显示文本及可查看的完整编号，不读取回调或其他隐藏属性。 */
export function cellSearchText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(cellSearchText).join(' ')
  if (node && typeof node === 'object' && 'props' in node) {
    const props = node.props as { children?: unknown;value?:unknown }
    if ('type' in node && node.type === Identifier && typeof props.value==='string')return props.value
    // 只带 value 的展示组件（如时间单元格 TimeText）按 value 参与搜索
    if (props.children == null && typeof props.value === 'string') return props.value
    return cellSearchText(props.children)
  }
  return ''
}
