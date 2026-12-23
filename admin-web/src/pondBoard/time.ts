// 基地当地时间（默认东八区）。表单用“年-月-日 时:分”，提交时带上时区。
const OFFSET = '+08:00'
const pad = (n: number) => String(n).padStart(2, '0')

function shanghaiParts(date = new Date()) {
  const local = new Date(date.getTime() + 8 * 3600_000)
  return { y: local.getUTCFullYear(), m: local.getUTCMonth() + 1, d: local.getUTCDate(), h: local.getUTCHours(), mi: local.getUTCMinutes() }
}

export function todayLocal(date = new Date()) {
  const p = shanghaiParts(date)
  return `${p.y}-${pad(p.m)}-${pad(p.d)}`
}

/** datetime-local 输入框的默认值：现在。 */
export function nowInputValue(date = new Date()) {
  const p = shanghaiParts(date)
  return `${p.y}-${pad(p.m)}-${pad(p.d)}T${pad(p.h)}:${pad(p.mi)}`
}

export function toInstant(inputValue: string, minusMinutes = 0) {
  const base = new Date(inputValue + ':00' + OFFSET)
  if (Number.isNaN(base.getTime())) throw new Error('请填写正确的时间')
  const value = new Date(base.getTime() - minusMinutes * 60_000)
  const p = shanghaiParts(value)
  return `${p.y}-${pad(p.m)}-${pad(p.d)}T${pad(p.h)}:${pad(p.mi)}:00${OFFSET}`
}

export function dateToInstant(day: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(day)) throw new Error('请填写正确的日期')
  return `${day}T08:00:00${OFFSET}`
}

/** 记录会翻到很早以前：不是今年的带上年份，免得去年和今年的同一天分不清。 */
export function recordTime(iso: string, now = new Date()) {
  const year = shanghaiParts(new Date(iso)).y
  return year === shanghaiParts(now).y ? shortTime(iso) : `${year}-${shortTime(iso)}`
}

export function shortTime(iso: string) {
  const p = shanghaiParts(new Date(iso))
  return `${pad(p.m)}-${pad(p.d)} ${pad(p.h)}:${pad(p.mi)}`
}
