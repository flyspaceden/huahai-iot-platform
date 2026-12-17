import { collectionInstant, collectionTime, collectionWall } from './collectionTime'

it('源基地北京时间跨日，与纽约宿主无关；未知用明确UTC', () => {
  expect(collectionTime('2026-10-18T23:30:00Z', 'Asia/Shanghai')).toBe('2026-10-19 07:30 北京时间'); expect(collectionTime('2026-10-18T23:30:00Z')).toBe('2026-10-18 23:30 协调世界时'); expect(collectionInstant('2026-10-19T08:30', 'Asia/Shanghai', '2026-10-18T23:30:13.123456Z')).toBe('2026-10-19T00:30:13.123456Z')
})
it('日期与时区不可用不默猜，纽约夏令时重复/空档拒绝替选', () => {
  expect(collectionTime('bad', 'Asia/Shanghai')).toBe('时间待核对'); expect(collectionTime('2026-10-18T23:30:00Z', 'Invalid/Zone')).toBe('时间待核对'); expect(() => collectionInstant('2026-11-01T01:30', 'America/New_York', '2026-11-01T08:00:00Z')).toThrow(/两次/); expect(() => collectionInstant('2026-03-08T02:30', 'America/New_York', '2026-03-08T08:00:00Z')).toThrow(/不存在/); expect(() => collectionWall('2026-02-31T00:00:00Z', 'UTC')).toThrow()
})
it('无原始时刻的新输入只转换唯一分钟，仍拒绝不存在和重复小时', () => {
  expect(collectionInstant('2026-10-20T08:30', 'Asia/Shanghai', '')).toBe('2026-10-20T00:30:00.000Z')
  expect(collectionInstant('2026-10-20T08:30', 'America/New_York', '')).toBe('2026-10-20T12:30:00.000Z')
  expect(() => collectionInstant('2026-03-08T02:30', 'America/New_York', '')).toThrow(/不存在/)
  expect(() => collectionInstant('2026-11-01T01:30', 'America/New_York', '')).toThrow(/两次/)
  const oldFold = '2026-11-01T06:30:13.123456789Z'
  expect(collectionInstant('2026-11-01T01:30', 'America/New_York', oldFold)).toBe(oldFold)
})
it('Intl无parts显示待核对，原时间参数不重写', () => {
  const raw = '2026-10-18T23:30:13.123456Z', spy = vi.spyOn(Intl.DateTimeFormat.prototype, 'formatToParts').mockImplementation(() => { throw new Error('unavailable') }); expect(collectionTime(raw, 'Asia/Shanghai')).toBe('时间待核对'); spy.mockRestore(); expect(collectionInstant('2026-10-19T07:30', 'Asia/Shanghai', raw)).toBe(raw)
})
