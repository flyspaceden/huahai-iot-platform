// 当地时间和带时区的时刻互相换算：输入框里填的、页面上显示的都按基地时区。
import { timeZoneLabel as zoneLabel } from './timeZoneLabel'

export function parseTime(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2})(\.\d{1,9})?)?(Z|[+-]\d{2}:\d{2})$/i.exec(value)
  if (!match || +match[1] < 1 || +match[4] > 23 || +match[5] > 59 || +(match[6] || 0) > 59 || match[8] !== 'Z' && (+match[8].slice(1, 3) > 23 || +match[8].slice(4) > 59)) throw new Error('请填写含时区的正确实际时间')
  const day = new Date(0); day.setUTCFullYear(+match[1], +match[2] - 1, +match[3]); day.setUTCHours(0, 0, 0, 0)
  if (day.getUTCFullYear() !== +match[1] || day.getUTCMonth() !== +match[2] - 1 || day.getUTCDate() !== +match[3] || !Number.isFinite(Date.parse(value))) throw new Error('请核对实际发生日期')
  return { instant: Date.parse(value), fraction: match[7] || '' }
}
function wall(instant: number, timeZone: string) {
  const parts = new Intl.DateTimeFormat('en-GB', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).formatToParts(new Date(instant))
  const result: Record<string, number> = {}; for (const part of parts) if (['year', 'month', 'day', 'hour', 'minute', 'second'].includes(part.type)) result[part.type] = Number(part.value)
  if (!['year', 'month', 'day', 'hour', 'minute', 'second'].every(key => Number.isInteger(result[key])) || parts.some(part => part.type === 'dayPeriod')) throw new Error('时间换算不可用，请填写完整时间')
  return result
}
const utc = (parts: Record<string, number>) => { const d = new Date(0); d.setUTCFullYear(parts.year, parts.month - 1, parts.day); d.setUTCHours(parts.hour, parts.minute, parts.second, 0); return d.getTime() }
const pad = (value: number, length = 2) => String(value).padStart(length, '0')
export function collectionWall(value: string, timeZone: string) { const p = wall(parseTime(value).instant, timeZone); return `${pad(p.year, 4)}-${pad(p.month)}-${pad(p.day)}T${pad(p.hour)}:${pad(p.minute)}` }
export function collectionInstant(value: string, timeZone: string, original: string) {
  const parsed = original ? parseTime(original) : null; if (parsed && value === collectionWall(original, timeZone)) return original
  const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})$/.exec(value); if (!match) throw new Error('请选择完整的日期与时间')
  const parts = { ...(parsed ? wall(parsed.instant, timeZone) : { second: 0 }), year: +match[1], month: +match[2], day: +match[3], hour: +match[4], minute: +match[5] }, local = utc(parts), offsets = new Set<number>()
  for (let h = -72; h <= 72; h += 3) { const instant = local + h * 3600000; offsets.add(utc(wall(instant, timeZone)) - Math.floor(instant / 1000) * 1000) }
  const candidates = [...offsets].map(offset => local - offset).filter(instant => { const actual = wall(instant, timeZone); return Object.keys(parts).every(key => actual[key] === parts[key as keyof typeof parts]) })
  if (candidates.length !== 1) throw new Error('这段当地时间不存在或出现两次，请填写带时区的完整时间')
  const instant = new Date(candidates[0]).toISOString()
  return parsed ? instant.replace(/\.\d{3}Z$/, parsed.fraction + 'Z') : instant
}
export function collectionTime(value?: string, timeZone?: string) { try { const chosen = !timeZone || timeZone === 'UNKNOWN' ? 'UTC' : timeZone; return collectionWall(value || '', chosen).replace('T', ' ') + ' ' + zoneLabel(chosen) } catch { return '时间待核对' } }
