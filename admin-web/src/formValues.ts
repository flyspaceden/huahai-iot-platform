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

/** Extract visible cell content, not component callbacks, hidden IDs or props. */
export function cellSearchText(node: unknown): string {
  if (typeof node === 'string' || typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(cellSearchText).join(' ')
  if (node && typeof node === 'object' && 'props' in node) {
    const props = node.props as { children?: unknown }
    return cellSearchText(props.children)
  }
  return ''
}
