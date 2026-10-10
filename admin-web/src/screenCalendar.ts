import { Solar } from 'lunar-typescript'

const beijingFormatter = new Intl.DateTimeFormat('en-US', { timeZone: 'Asia/Shanghai', calendar: 'gregory', year: 'numeric', month: '2-digit', day: '2-digit' })
export function beijingDateKey(date: Date) {
  const parts = beijingFormatter.formatToParts(date)
  const field = (type: string) => parts.find(part => part.type === type)!.value
  return `${field('year')}-${field('month')}-${field('day')}`
}
export function calendarDay(key: string) {
  const [year, month, day] = key.split('-').map(Number)
  const solar = Solar.fromYmd(year, month, day)
  const lunar = solar.getLunar()
  return { key, solarLabel: `${year}年${month}月${day}日`, weekday: `星期${solar.getWeekInChinese()}`,
    lunarLabel: `${lunar.getMonthInChinese()}月${lunar.getDayInChinese()}`,
    lunarYear: `${lunar.getYearInGanZhi()}年`, yi: lunar.getDayYi(), ji: lunar.getDayJi() }
}
export type CalendarDay = ReturnType<typeof calendarDay>
