// 表格里的时间：后端给的是完整 ISO 时间（如 2026-11-20T02:57:59.141244+08:00），直接渲染会撑破时间列、压进相邻列。
// 统一显示为基地当地时间（东八区）的短格式“11-20 02:57:59”，跨年时带上年份；完整原文放在 title 里，悬停可看。
const ISO = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?$/
const pad = (n: number) => String(n).padStart(2, '0')

function shanghai(date: Date) {
  const local = new Date(date.getTime() + 8 * 3600_000)
  return { y: local.getUTCFullYear(), m: local.getUTCMonth() + 1, d: local.getUTCDate(), h: local.getUTCHours(), mi: local.getUTCMinutes(), s: local.getUTCSeconds() }
}

/** ISO 时间 → “MM-DD HH:mm:ss”（不是今年时为“YYYY-MM-DD HH:mm:ss”）；已是可读格式或不是时间的文字（如“尚未提交”）原样返回。 */
export function shortDateTime(value: string | null | undefined, now = new Date()): string {
  if (value == null) return '—'
  const raw = String(value).trim()
  if (!ISO.test(raw)) return raw || '—'
  // 没带时区的按东八区理解，与后台其它时间一致
  const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/.test(raw) ? raw : raw + '+08:00'
  const date = new Date(zoned)
  if (Number.isNaN(date.getTime())) return raw
  const p = shanghai(date)
  const day = `${pad(p.m)}-${pad(p.d)} ${pad(p.h)}:${pad(p.mi)}:${pad(p.s)}`
  return p.y === shanghai(now).y ? day : `${p.y}-${day}`
}

/** 表格时间单元格：短格式显示，完整原文在 title（悬停）里。 */
export function TimeText({ value, className }: { value: string | null | undefined; className?: string }) {
  const text = shortDateTime(value)
  const raw = value == null ? '' : String(value)
  return ISO.test(raw.trim())
    ? <time className={className} dateTime={raw} title={raw}>{text}</time>
    : <span className={className}>{text}</span>
}
