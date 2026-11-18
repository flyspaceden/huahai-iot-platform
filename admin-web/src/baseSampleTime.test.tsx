import { act, render, screen, waitFor } from '@testing-library/react'
import { AdminPondContext, type AdminPondValue } from './AdminPondContext'
import { baseSampleTime, sampleInstant, useBaseBusinessTimezone } from './baseSampleTime'
const settings = vi.hoisted(() => vi.fn())
vi.mock('./api/farm', () => ({ FarmClient: class { request = settings; organizationPath(company: string, path: string) { return '/organizations/' + company + path } } }))
const instant = '2026-11-08T21:46:56.228Z', ms = 1794174416228
const value = (base = 'base-a', company = 'company-a'): AdminPondValue => ({ unit: { unit_id: 'pond', organization_id: company, station_id: base, code: '34', name: '34号塘', status: 'ACTIVE' }, gateways: [], gatewaysLoading: false, gatewaysError: '', canWrite: true, scope: {}, scopeKey: company + ':' + base, isCurrent: () => true, refresh() {} })
function Harness({two=false}:{two?:boolean}) { const zone = useBaseBusinessTimezone(); return <><p>技术接入已完成</p>{(two?[ms,ms+111]:[ms]).map(value=><time key={value} title={sampleInstant(value)}>{baseSampleTime(value, zone)}</time>)}</> }
beforeEach(() => { settings.mockReset() })
it('同一epoch按明确基地时区显示完整秒数，不使用电脑纽约时区', () => {
 expect(baseSampleTime(ms, 'Asia/Shanghai')).toBe('2026-11-09 05:46:56')
 expect(baseSampleTime(instant, 'Asia/Shanghai')).toBe('2026-11-09 05:46:56')
 expect(baseSampleTime(ms, 'America/New_York')).toBe('2026-11-08 16:46:56')
 expect(sampleInstant(ms)).toBe(instant)
 expect(baseSampleTime(0, 'UTC')).toBe('1970-01-01 00:00:00')
})
it('未知时区和无偏移原时刻保持短未知，不擅自采用UTC或北京时间', () => {
 for (const zone of [undefined, null, '', 'UNKNOWN', 'INVALID/ZONE']) expect(baseSampleTime(ms, zone)).toBe('时间待核对')
 expect(baseSampleTime('2026-11-08T21:46:56', 'Asia/Shanghai')).toBe('时间待核对')
 expect(baseSampleTime(NaN, 'Asia/Shanghai')).toBe('时间待核对')
})
it('同页两采样只读取一次基地设置，受限403不改变技术完成或原epoch', async () => {
 settings.mockRejectedValue({ reasonCode: 'SCOPE_FORBIDDEN', status: 403 })
 render(<AdminPondContext.Provider value={value()}><Harness two /></AdminPondContext.Provider>)
 await waitFor(() => expect(settings).toHaveBeenCalledTimes(1))
 expect(screen.getByText('技术接入已完成')).toBeVisible(); expect(screen.getAllByText('时间待核对').map(el=>el.title)).toEqual([instant,'2026-11-08T21:46:56.339Z'])
 expect(settings.mock.calls[0][0]).toBe('/organizations/company-a/stations/base-a/settings')
})
it('切公司或基地立即隐藏旧时区，丢弃上一范围迟到设置', async () => {
 let finish!: (value: unknown) => void
 settings.mockImplementation((path: string) => path.includes('company-a') ? new Promise(resolve => { finish = resolve }) : Promise.resolve({ organization_id: 'company-b', station_id: 'base-b', business_timezone: 'Asia/Shanghai' }))
 const view = render(<AdminPondContext.Provider value={value()}><Harness /></AdminPondContext.Provider>)
 await waitFor(() => expect(finish).toBeTypeOf('function'))
 view.rerender(<AdminPondContext.Provider value={value('base-b', 'company-b')}><Harness /></AdminPondContext.Provider>)
 expect(await screen.findByText('2026-11-09 05:46:56')).toBeVisible()
 await act(async () => finish({ organization_id: 'company-a', station_id: 'base-a', business_timezone: 'America/New_York' }))
 expect(screen.queryByText('2026-11-08 16:46:56')).not.toBeInTheDocument()
})
it('必要选项已有明确时区时复用，不额外请求设置', () => {
 const context = value(); Object.assign(context.unit!, { business_timezone: 'Asia/Shanghai' })
 render(<AdminPondContext.Provider value={context}><Harness /></AdminPondContext.Provider>)
 expect(screen.getByText('2026-11-09 05:46:56')).toBeVisible(); expect(settings).not.toHaveBeenCalled()
})
