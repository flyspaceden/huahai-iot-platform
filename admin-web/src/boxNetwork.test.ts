import { linkInUse, NETWORK_REASON, networkLine, networkProblem, ssidHex, type BoxNetwork, type NetworkForm } from './boxNetwork'

const HEX = ssidHex('示例果园')
const desired = (over: Partial<NonNullable<BoxNetwork['desired']>> = {}): NonNullable<BoxNetwork['desired']> => ({
  version: 4, primary: 'LTE', backup: true, lte_apn: '', wifi_ssid_hex: HEX, via: 'REMOTE', status: 'APPLIED', reason_code: null, can_retry: false, updated_at: '2026-12-31T04:00:00Z', updated_by_name: '示例管理员', ...over,
})
const reported = (over: Partial<NonNullable<BoxNetwork['reported']>> = {}): NonNullable<BoxNetwork['reported']> => ({
  at: '2026-12-31T04:10:00Z', link: 'LTE', role: 'PRIMARY', active_version: 4, signal: 23, wifi_ssid_hex: HEX, backup_ok: true, backup_reason: null, last_switch: null, blocked: null, ...over,
})
const network = (want: Parameters<typeof desired>[0] | null = {}, now: Parameters<typeof reported>[0] = {}): BoxNetwork =>
  ({ support: 'READY', seal_key: null, desired: want && desired(want), reported: reported(now) })
const main = (value: BoxNetwork, online = true) => networkLine(value, online).main

describe('联网方式这一行', () => {
  beforeEach(() => { vi.useFakeTimers({ now: new Date('2026-12-31T08:00:00Z') }) })
  afterEach(() => { vi.useRealTimers() })

  it('已换好：现在用的网、信号、备用', () => {
    expect(networkLine(network(), true)).toEqual({ main: '4G，信号好', sub: '备用 WiFi：示例果园', tone: 'ok' })
    expect(networkLine(network({ primary: 'WIFI' }, { link: 'WIFI', signal: -70 }), true)).toEqual({ main: 'WiFi：示例果园，信号一般', sub: '备用 4G', tone: 'ok' })
    expect(networkLine(network(null, { link: 'WIFI', role: 'LEGACY', signal: -60 }), true)).toEqual({ main: 'WiFi：示例果园，信号好', sub: null, tone: 'ok' })
  })
  it.each([['LTE', 20, '好'], ['LTE', 19, '一般'], ['LTE', 10, '一般'], ['LTE', 9, '差'], ['WIFI', -65, '好'], ['WIFI', -66, '一般'], ['WIFI', -75, '一般'], ['WIFI', -76, '差']] as const)('%s 信号 %i：%s', (link, signal, word) => {
    expect(main(network({ primary: link }, { link, signal }))).toMatch(new RegExp(`，信号${word}$`))
  })
  it('读不出信号就不写', () => {
    expect(main(network({}, { signal: null }))).toBe('4G')
    expect(main(network({}, { signal: 99 }))).toBe('4G')
  })
  it('等盒子来取、离线、等 USB、正在试', () => {
    expect(networkLine(network({ status: 'PENDING' }), true)).toMatchObject({ main: '等盒子来取（一般 1 分钟，最多 10 分钟）', tone: 'wait' })
    expect(main(network({ status: 'PENDING' }), false)).toBe('盒子离线，上线后才会取')
    expect(main(network({ status: 'PENDING', via: 'USB' }), false)).toBe('等现场用 USB 写入')
    expect(main(network({ status: 'PENDING' }, { blocked: 'APP_TRIAL' }))).toBe('盒子正在忙别的，忙完就来取')
    expect(main(network({ status: 'FETCHED' }))).toBe('盒子正在试')
  })
  it('没换成、密码已删、盒子没在用这份', () => {
    expect(networkLine(network({ status: 'FAILED', reason_code: 'WIFI_AUTH_FAILED' }, { link: 'WIFI' }), true)).toMatchObject({ main: '没换成，仍在用 WiFi：密码不对', tone: 'bad' })
    expect(main(network({ status: 'FAILED', reason_code: 'SOMETHING_NEW' }))).toBe('没换成，仍在用 4G')
    expect(main(network({ status: 'EXPIRED' }))).toBe('密码已删除，请重新填写')
    expect(main(network({ status: 'OVERRIDDEN' }))).toBe('盒子没在用这份设置，请重新保存')
  })
  it('在用备用、在用退路、备用没通', () => {
    const last_switch = { at: 1798691460, reason: 'PRIMARY_DOWN', from: 'LTE', to: 'WIFI' } as const
    expect(main(network({}, { link: 'WIFI', role: 'BACKUP', last_switch }))).toBe('主用 4G 断了，正在用备用 WiFi，12:31 换的')
    expect(main(network({}, { link: 'WIFI', role: 'BACKUP', last_switch: { ...last_switch, at: last_switch.at - 86400 } }))).toBe('主用 4G 断了，正在用备用 WiFi，12-30 12:31 换的')
    expect(main(network({}, { link: 'WIFI', role: 'BACKUP', last_switch: { ...last_switch, at: null } }))).toBe('主用 4G 断了，正在用备用 WiFi')
    expect(main(network({}, { link: 'WIFI', role: 'FALLBACK' }))).toBe('主用和备用都连不上，正在用原来的 WiFi')
    expect(main(network({ backup: false }, { role: 'FALLBACK' }))).toBe('主用连不上，正在用原来的 4G')
    expect(networkLine(network({}, { backup_ok: false, backup_reason: 'WIFI_AUTH_FAILED' }), true)).toMatchObject({ main: '4G，信号好', sub: '备用 WiFi 没连上：密码不对' })
  })
  it('离线时不说“正在用”，也不写旧信号', () => {
    expect(networkLine(network(), false)).toEqual({ main: '离线前用 4G', sub: '备用 WiFi：示例果园', tone: 'wait' })
    expect(main(network({}, { link: 'WIFI', role: 'BACKUP' }), false)).toBe('离线前用备用 WiFi：示例果园')
    expect(main(network({ status: 'FAILED', reason_code: 'LTE_NO_SIM' }), false)).toBe('没换成：没读到 SIM 卡')
  })
  it('约定的原因码都有说法', () => {
    for (const code of ['WIFI_NOT_FOUND', 'WIFI_AUTH_FAILED', 'WIFI_FAILED', 'WIFI_PASSWORD_MISSING', 'LTE_NO_SIM', 'LTE_NO_SIGNAL', 'LTE_CONNECT_FAILED', 'PLATFORM_UNREACHABLE', 'SETTINGS_INVALID', 'POWER_LOST', 'LAN_SUBNET_CLASH', 'PASSWORD_UNREADABLE'])
      expect(NETWORK_REASON[code], code).toMatch(/[\u3400-\u9fff]/)
  })
})

it('现在用哪种网：有报告看报告，没有看型号', () => {
  const hardware = { network_mode: 'WIFI' as const }
  expect(linkInUse({ hardware, network: network() })).toBe('LTE')
  expect(linkInUse({ hardware, network: { ...network(), reported: null } })).toBe('WIFI')
  expect(linkInUse({ hardware, network: { ...network(), support: 'UNSUPPORTED' } })).toBe('WIFI')
  expect(linkInUse({ hardware })).toBe('WIFI')
  expect(linkInUse({ hardware: null })).toBeUndefined()
})

describe('填的内容', () => {
  const form = (over: Partial<NetworkForm> = {}): NetworkForm => ({ primary: 'WIFI', backup: false, lteApn: '', wifiSsid: '示例果园', wifiPassword: 'test-pass-01', ...over })
  it('名称：中文、带空格、正好 32 字节都行，超过不行', () => {
    expect(networkProblem(form(), null)).toBeNull()
    expect(networkProblem(form({ wifiSsid: ' 示例 果园' }), null)).toBeNull()
    expect(networkProblem(form({ wifiSsid: '果'.repeat(10) + 'ab' }), null)).toBeNull()
    expect(networkProblem(form({ wifiSsid: '果'.repeat(11) }), null)).toMatch(/太长/)
    expect(networkProblem(form({ wifiSsid: '' }), null)).toBe('请填 WiFi 名称')
  })
  it('密码留空：名称没变可以，变了或盒子没存过不行', () => {
    expect(networkProblem(form({ wifiPassword: '' }), HEX)).toBeNull()
    expect(networkProblem(form({ wifiPassword: '', wifiSsid: '示例果园2' }), HEX)).toBe('换了 WiFi 名称，要重新填密码')
    expect(networkProblem(form({ wifiPassword: '' }), null)).toBe('请填 WiFi 密码')
    expect(networkProblem(form({ wifiPassword: '短' }), HEX)).toMatch(/8–63 位/)
  })
  it('只看用到的那种网', () => {
    expect(networkProblem(form({ primary: 'LTE', wifiSsid: '', wifiPassword: '' }), null)).toBeNull()
    expect(networkProblem(form({ primary: 'LTE', backup: true, wifiSsid: '' }), null)).toBe('请填 WiFi 名称')
    expect(networkProblem(form({ primary: 'LTE', lteApn: '接入点' }), null)).toMatch(/^接入点/)
    expect(networkProblem(form({ lteApn: '接入点' }), null)).toBeNull()
  })
})
