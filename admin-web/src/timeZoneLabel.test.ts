import { timeZoneLabel } from './timeZoneLabel'

it.each([['Asia/Shanghai', '北京时间'], ['Asia/Hong_Kong', '香港时间'], ['Asia/Taipei', '台北时间'], ['America/New_York', '纽约时间'], ['America/Los_Angeles', '洛杉矶时间'], ['Europe/London', '伦敦时间'], ['Australia/Sydney', '悉尼时间'], ['UTC', '协调世界时'], ['Etc/UTC', '协调世界时']])('时区%s只显示中文且不改原标识', (zone, name) => { expect(timeZoneLabel(zone)).toBe(name) })
it.each(['Invalid/Zone', 'Etc/GMT+5', '', null, undefined])('未知或仅偏移时区%s不猜名称', zone => { expect(timeZoneLabel(zone)).toBe('时区未识别') })
it('已有国际时区可采用Intl中文名称，Intl不可用时安全提示', () => { expect(timeZoneLabel('Europe/Paris')).toMatch(/[\u3400-\u9fff]/); const spy = vi.spyOn(Intl, 'DateTimeFormat').mockImplementation(() => { throw Error('unavailable') }); expect(timeZoneLabel('Europe/Paris')).toBe('时区未识别'); expect(timeZoneLabel('Asia/Shanghai')).toBe('北京时间'); spy.mockRestore() })
