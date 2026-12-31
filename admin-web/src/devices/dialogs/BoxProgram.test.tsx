// 插 USB 换程序，和程序太旧的盒子改用 4G：盒子这头真的执行，后台接口用假的。
import { execFileSync } from 'node:child_process'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { PermissionContext } from '../../PermissionContext'
import { boxInfo, boxNetwork, deviceAccess, ids, twoBusDetail } from '../../test/devicesMock'
import { unhex } from '../../test/gatewayDevice'
import { boots, firmware, installedBox, NEW, OLD, release, stage } from '../../test/programDevice'
import { BoxNetworkDialog } from './BoxNetwork'
import { BoxProgramDialog } from './BoxProgram'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: api }))
const SESSION = 'aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa', SECRET = 'test-pass-01'
const request = vi.fn(), onDone = vi.fn(), onClose = vi.fn()
const client = { request, organizationPath: (_org: string, path: string) => path } as unknown as FarmClient
const failure = (reasonCode: string, status: number) => Object.assign(new Error('x'), { reasonCode, status })
let box: Awaited<ReturnType<typeof installedBox>>, app: Record<string, unknown>, latest: typeof NEW, order: string[]

beforeEach(async () => {
  box = await installedBox(); latest = NEW; order = []; onDone.mockReset(); onClose.mockReset()
  app = { deployment_version: 5, deployment_id: null, status: 'HEALTHY', active_version: OLD.version, previous_version: null, desired_version: null, capability_ready: true, hardware: 'ED2-V1' }
  api.read.mockReset().mockImplementation(async (path: string) => {
    if (path.includes('/application-state')) return { ...app }
    if (path.endsWith('?files=true')) { order.push('取文件'); return latest }
    if (path === '/gateway-app-releases') return [{ version: latest.version, target_hardware: 'ED2-V1' }]
    if (path === '/gateway-install-bundles') return [{ bundle_id: 'b', version: latest.version, latest: true, hardware: 'ED2-V1' }]
    if (path.startsWith('/gateway-onboardings')) return [{ id: SESSION, gateway_id: ids.twoBusBox }]
    throw failure('RESOURCE_NOT_FOUND', 404)
  })
  api.mutate.mockReset().mockImplementation(async () => { order.push('登记升级'); return {} })
  request.mockReset().mockImplementation(async (_path, _method, sent) => { order.push('登记联网'); return { ...boxNetwork(), support: 'UNSUPPORTED', desired: { ...boxNetwork().desired!, version: 9, primary: sent.primary, backup: sent.backup, wifi_ssid_hex: null, via: 'USB', status: 'PENDING' } } })
})
afterEach(async () => { await box.dispose(); vi.unstubAllGlobals(); Reflect.deleteProperty(navigator, 'serial') })

const one = twoBusDetail()
const old = () => ({ ...one, box: { ...boxInfo('OFFLINE'), gateway_id: ids.twoBusBox }, settings: { ...one.settings, wifi_ssid_hex: null, network: boxNetwork({ support: 'UNSUPPORTED', seal_key: null, desired: null, reported: null }) } })
const show = (Dialog: typeof BoxNetworkDialog, codes = ['gateway:create', 'gateway:update']) =>
  render(<PermissionContext.Provider value={deviceAccess(codes, []).functions}><Dialog client={client} org={ids.org} detail={old()} onClose={onClose} onDone={onDone} /></PermissionContext.Provider>)
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const wait = { timeout: 20000 }
const resets = async () => (await box.snapshot()).events.filter(event => event.to === 'reset').length
const SAID = '新程序已装好，盒子正在重启，可能会再重启一次。10 分钟内别断电，程序变成 2.5.0-ed2 才算换好。一直没上线，就再插 USB 点一次'
const STALLED = /就给盒子断电再通电/

it('旧程序、现场只有 4G：插一次 USB 换好程序、写好联网设置，只重启一次', async () => {
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  expect(await screen.findByText(/用不了 4G。会先换成 2.5.0-ed2/)).toBeVisible()
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith(SAID, { pending: false, written: 9, upgrade: true }), wait)
  expect(order).toEqual(['取文件', '登记升级', '登记联网'])
  expect(api.mutate.mock.calls[0].slice(1, 3)).toEqual(['POST', { gateway_id: ids.twoBusBox, release_version: '2.5.0-ed2', expected_version: 5, replace_pending: true }])
  expect(request.mock.calls[0][2]).toMatchObject({ primary: 'LTE', backup: false, wifi_ssid: null, via: 'USB' })
  expect(JSON.parse(unhex((await box.snapshot()).files['network_settings.json'])).current).toEqual({ version: 9, primary: 'LTE', backup: false, lte: { apn: '' }, wifi: null })
  expect(boots(box.root)).toBe('2.5.0-ed2 TRIAL_READY')
  expect(await resets()).toBe(1)
}, 30000)

it('断在写好设置、没装完程序：旧程序照常启动；再点一次做完', async () => {
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  await screen.findByText(/会先换成/)
  request.mockImplementationOnce(async (path, method, sent) => { const saved = await request.getMockImplementation()!(path, method, sent); await box.set({ cut_after: 12 }); return saved })
  click('用 USB 改')
  expect(await screen.findByText(/重新插好 USB 再点一次，会接着做完/, undefined, wait)).toBeVisible()
  expect((await box.snapshot()).files['network_settings.json']).toBeDefined()
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
  await box.set({ cut_after: null })
  app = { ...app, status: 'PENDING_RELEASE', desired_version: NEW.version }
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalled(), wait)
  // 同一版已经登记过，不再登记
  expect(api.mutate).toHaveBeenCalledTimes(1)
  expect(boots(box.root)).toBe('2.5.0-ed2 TRIAL_READY')
}, 60000)

it('4G 没试通：什么都没登记、没换', async () => {
  await box.set({ lte: { sim: false, signal: 22, dial: true, platform: true, on: false } })
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  await screen.findByText(/会先换成/)
  click('用 USB 改')
  expect(await screen.findByText(/没读到 SIM 卡/, undefined, wait)).toBeVisible()
  // 盒子的程序被 USB 停下了：没接着做就让它自己重启回去
  await waitFor(async () => expect(await resets()).toBe(1))
  expect(screen.queryByText(STALLED)).toBeNull()
  expect(order).toEqual(['取文件'])
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
}, 30000)

it('没有能用 4G 的新程序、没有换程序的权限：说清楚，按钮不能点', async () => {
  latest = release('2.4.0-ed2', { 'application.py': 'pass\n' })
  const view = show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  expect(await screen.findByText('要先换程序才能用 4G，现在没有可换的新程序。')).toBeVisible()
  expect(screen.getByRole('button', { name: '用 USB 改' })).toBeDisabled()
  view.unmount()
  for (const codes of [['gateway:create'], ['gateway:update']]) {
    const again = show(BoxNetworkDialog, codes)
    fireEvent.click(screen.getByRole('radio', { name: '4G' }))
    expect(screen.getByText(/你的账号不能给盒子换程序/)).toBeVisible()
    expect(screen.getByRole('button', { name: '用 USB 改' })).toBeDisabled()
    again.unmount()
  }
})

it('只改 WiFi：不换程序，照原来的写法改盒子配置', async () => {
  await box.set({ wifi: { ssid: '示例果园2', password: SECRET } })
  show(BoxNetworkDialog)
  fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
  click('用 USB 改')
  expect(await screen.findByRole('alert')).toHaveTextContent('请填 WiFi 密码')
  fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('WiFi 已改好，盒子正在重启'), wait)
  expect(unhex((await box.snapshot()).files['device_config.py'])).toContain(SECRET)
  expect(order).toEqual([])
  expect(JSON.stringify([request.mock.calls, api.read.mock.calls, api.mutate.mock.calls])).not.toContain(SECRET)
}, 30000)

it('单独换程序：换好重启；没有更新版本时说清楚', async () => {
  const view = show(BoxProgramDialog)
  expect(await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')).toBeVisible()
  click('连接盒子并换程序')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith(SAID, { pending: false, upgrade: true }), wait)
  expect(boots(box.root)).toBe('2.5.0-ed2 TRIAL_READY')
  expect(await resets()).toBe(1)
  view.unmount()
  app = { ...app, active_version: NEW.version }
  const again = show(BoxProgramDialog)
  expect(await screen.findByText('没有可换的新程序。')).toBeVisible()
  expect(screen.queryByRole('button', { name: '连接盒子并换程序' })).toBeNull()
  again.unmount()
  show(BoxProgramDialog, ['gateway:create'])
  expect(screen.getByText(/你的账号不能给盒子换程序/)).toBeVisible()
}, 30000)

it('登记时：后台已在升到同一版就接着装；在升别的版本、不兼容就不装', async () => {
  api.mutate.mockRejectedValueOnce(failure('APP_RELEASE_NOT_COMPATIBLE', 409))
  show(BoxProgramDialog)
  await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')
  click('连接盒子并换程序')
  expect(await screen.findByText('这个版本不适合这台盒子。', undefined, wait)).toBeVisible()
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
  api.mutate.mockImplementation(async () => { throw failure('APP_RELEASE_DEPLOYMENT_CONFLICT', 409) })
  click('连接盒子并换程序')
  expect(await screen.findByText('盒子 6 小时内还联系过平台，正在远程升级。等它升完，或离线满 6 小时再换', undefined, wait)).toBeVisible()
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
  api.mutate.mockImplementation(async () => { app = { ...app, status: 'PENDING_RELEASE', desired_version: NEW.version }; throw failure('APP_RELEASE_DEPLOYMENT_CONFLICT', 409) })
  click('连接盒子并换程序')
  await waitFor(() => expect(onDone).toHaveBeenCalled(), wait)
  expect(boots(box.root)).toBe('2.5.0-ed2 TRIAL_READY')
}, 60000)

it('后台停在升别的版本：照样登记，交给后端顶掉；版本变了重读再发，并发冲突用同一个编号重发，编号冲突换新编号', async () => {
  app = { ...app, status: 'PENDING_RELEASE', desired_version: '2.4.0-ed2' }
  api.mutate.mockImplementationOnce(async () => { app = { ...app, deployment_version: 6 }; throw failure('VERSION_CONFLICT', 409) })
    .mockRejectedValueOnce(failure('SERIALIZATION_CONFLICT', 409)).mockRejectedValueOnce(failure('IDEMPOTENCY_CONFLICT', 409))
  show(BoxProgramDialog)
  await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')
  click('连接盒子并换程序')
  await waitFor(() => expect(onDone).toHaveBeenCalled(), wait)
  const sent = api.mutate.mock.calls.map(call => call[2]), keys = api.mutate.mock.calls.map(call => call[3].idempotencyKey)
  expect(sent.map(body => [body.expected_version, body.replace_pending])).toEqual([[5, true], [6, true], [6, true], [6, true]])
  expect(keys[1]).toBe(keys[2])
  expect(new Set(keys).size).toBe(3)
  expect(boots(box.root)).toBe('2.5.0-ed2 TRIAL_READY')
}, 30000)

it('后台还不知道、盒子里其实已经是更新的程序：不换回去', async () => {
  const NEWER = release('2.6.0-ed2', { 'application.py': 'pass\n' })
  stage(box.root, NEWER, 'm.install(json.loads(raw), manifest_raw=raw)')
  firmware(box.root, 'm.trial_boot(); m.mark_healthy()')
  show(BoxProgramDialog)
  await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')
  click('连接盒子并换程序')
  expect(await screen.findByText(/盒子里已经是更新的 2.6.0-ed2/, undefined, wait)).toBeVisible()
  expect(api.mutate).not.toHaveBeenCalled()
}, 30000)

it('插错盒子：不取文件、不登记、不写', async () => {
  const read = api.read.getMockImplementation()!
  api.read.mockImplementation(async (path: string) => path.startsWith('/gateway-onboardings') ? [{ id: SESSION, gateway_id: ids.otherBox }] : read(path))
  show(BoxProgramDialog)
  await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')
  click('连接盒子并换程序')
  expect(await screen.findByText(/插着的不是这台盒子/, undefined, wait)).toBeVisible()
  expect(order).toEqual([])
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
}, 30000)

it('传到一半拔线：说清楚不接着装要断电再通电；重新插好能接着做', async () => {
  show(BoxProgramDialog)
  await screen.findByText('2.3.0-ed2 → 2.5.0-ed2')
  click('连接盒子并换程序')
  await screen.findByText(/正在传新程序/, undefined, wait)
  box.unplug()
  expect(await screen.findByText(/新程序还没传完就断开了/, undefined, wait)).toBeVisible()
  expect(screen.getByText('不接着装，就给盒子断电再通电，它才会接着工作。')).toBeVisible()
  expect(await resets()).toBe(0)
  click('连接盒子并换程序')
  await waitFor(() => expect(onDone).toHaveBeenCalled(), wait)
}, 30000)

const inBox = async (version: string) => {
  stage(box.root, release(version, { 'application.py': 'pass\n' }), 'm.install(json.loads(raw), manifest_raw=raw)')
  firmware(box.root, 'm.trial_boot(); m.mark_healthy()')
}
const saved = async () => JSON.parse(unhex((await box.snapshot()).files['network_settings.json'])).current

it('盒子里的程序比平台最新版还新：改成 4G 不换程序，直接写联网设置', async () => {
  await inBox('2.6.0-ed2')
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  await screen.findByText(/会先换成/)
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启', { pending: false, written: 9 }), wait)
  expect(order).toEqual(['登记联网'])
  expect((await saved()).primary).toBe('LTE')
  expect(boots(box.root)).toBe('2.6.0-ed2 HEALTHY')
}, 30000)

const onlyWifi = async () => {
  await box.set({ wifi: { ssid: '示例果园2', password: SECRET } })
  request.mockImplementation(async (_path, _method, sent) => { order.push('登记联网'); return { ...boxNetwork(), desired: { ...boxNetwork().desired!, version: 9, primary: sent.primary, backup: sent.backup, wifi_ssid_hex: 'e7a4bae4be8be69e9ce59bad32', via: 'USB', status: 'PENDING' } } })
  show(BoxNetworkDialog)
  fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
  fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启', { pending: false, written: 9 }), wait)
  expect(await saved()).toMatchObject({ version: 9, primary: 'WIFI', backup: false, wifi: { ssid: '示例果园2', password: SECRET } })
  return unhex((await box.snapshot()).files['device_config.py']).includes(SECRET)
}
/** 照固件自己的办法看：会不会当成“装机 WiFi 改过”盖掉新设置；开机连的装机 WiFi 是不是就是要用的，不用断开重连。 */
const seenByFirmware = () => execFileSync('python3', ['-c', `
import sys, types
sys.dont_write_bytecode = True
sys.path.insert(0, '../firmware/ed1_v2')
import net_switch as n
config = types.SimpleNamespace(); exec(open(sys.argv[1] + '/device_config.py').read(), config.__dict__)
state = n.load_state(sys.argv[1] + '/network_settings.json')
own = n._entries(state['current'], (n.PRIMARY, n.BACKUP))
if own[0][1] == n.LTE: own = own[1:]
print(state['config_mark'] == n.config_wifi_mark(config), own[0][1:] == (n.WIFI, n.legacy_settings(config)['wifi']))
`, box.root], { input: '' }).toString().trim()

const marked = (): [boolean, boolean] => {
  const [kept, same] = execFileSync('python3', ['-c', `
import sys, types, json
sys.dont_write_bytecode = True
sys.path.insert(0, '../firmware/ed1_v2')
import net_switch as n
config = types.SimpleNamespace(); exec(open(sys.argv[1] + '/device_config.py').read(), config.__dict__)
state = n._read_state(sys.argv[1] + '/network_settings.json')
mark = n.config_wifi_mark(config)
print(state['config_mark'] in (None, mark), state['config_mark'] == mark)
`, box.root], { input: '' }).toString().trim().split(' ').map(text => text === 'True')
  return [kept, same]
}

it('只用 WiFi，盒子里其实已经是新程序：装机 WiFi 和联网设置一起改，只重启一次', async () => {
  await inBox('2.5.0-ed2')
  // 退回旧程序时，旧程序也要连得上
  expect(await onlyWifi()).toBe(true)
  expect(await resets()).toBe(1)
  expect(order).toEqual(['登记联网'])
  expect(seenByFirmware()).toBe('True True')
}, 30000)

it('盒子正在换回旧程序：先停下，什么都不写', async () => {
  await inBox('2.5.0-ed2')
  firmware(box.root, 'm.rollback()')
  const before = (await box.snapshot()).files
  show(BoxNetworkDialog)
  fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
  fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
  for (const link of ['WiFi', '4G']) {
    fireEvent.click(screen.getByRole('radio', { name: link }))
    if (link === '4G') await screen.findByText(/会先换成/)
    click('用 USB 改')
    expect(await screen.findByText('盒子正在换回旧程序，10 分钟后再来', undefined, wait)).toBeVisible()
    await waitFor(() => expect(screen.getByRole('button', { name: '用 USB 改' })).toBeEnabled(), wait)
  }
  expect(order).toEqual([])
  expect((await box.snapshot()).files).toEqual(before)
}, 30000)

const NO_BACKUP = '。备用 WiFi 没连上，请核对名称和密码。盒子重启后会自己再试'
/** 试完 4G 和 WiFi 都关着。 */
const radios = () => box.run('import network\nprint(network.WLAN.on, network.WLAN.linked, network.LTE.opened)')

it.each([['密码不对', { wifi: { ssid: '示例果园2', password: 'test-pass-02' } }], ['扫描出错', { wifi: { ssid: '示例果园2', password: SECRET }, fault: 'scan-fails' }]])('主用 4G、备用 WiFi 没试通（%s）：不拦，设置照写，装机 WiFi 不动，最后说一句', async (_name, state) => {
  await inBox('2.5.0-ed2')
  await box.set(state)
  const before = (await box.snapshot()).files['device_config.py']
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '断了自动换到 WiFi' }))
  fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
  fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
  await screen.findByText(/会先换成/)
  request.mockImplementation(async (_path, _method, sent) => { order.push(await radios()); return { ...boxNetwork(), desired: { ...boxNetwork().desired!, version: 9, primary: sent.primary, backup: sent.backup, wifi_ssid_hex: 'e7a4bae4be8be69e9ce59bad32', via: 'USB', status: 'PENDING' } } })
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启' + NO_BACKUP, { pending: false, written: 9 }), wait)
  expect(await saved()).toMatchObject({ primary: 'LTE', backup: true, wifi: { ssid: '示例果园2', password: SECRET } })
  expect((await box.snapshot()).files['device_config.py']).toBe(before)
  expect(order).toEqual(['False False False'])
  expect(await resets()).toBe(1)
}, 30000)

it('主用 4G、备用 WiFi：试通了就连装机 WiFi 一起改，断在中间不会丢掉 4G', async () => {
  await box.set({ wifi: { ssid: '示例果园2', password: SECRET } })
  await inBox('2.5.0-ed2')
  await box.run(`f=open('/network_settings.json','w'); f.write('{}'); f.close()`)
  request.mockImplementation(async (_path, _method, sent) => ({ ...boxNetwork(), desired: { ...boxNetwork().desired!, version: 9, primary: sent.primary, backup: sent.backup, wifi_ssid_hex: 'e7a4bae4be8be69e9ce59bad32', via: 'USB', status: 'PENDING' } }))
  show(BoxNetworkDialog)
  fireEvent.click(screen.getByRole('radio', { name: '4G' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '断了自动换到 WiFi' }))
  fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
  fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
  await screen.findByText(/会先换成/)
  const steps: Array<[boolean, boolean]> = []
  // 每次改完都看一眼：设置写进去了没有、固件会不会当成“装机 WiFi 改过”去盖掉它
  const command = box.commands.push.bind(box.commands)
  box.commands.push = (...codes) => { try { steps.push(marked()) } catch { /* 还没写 */ } return command(...codes) }
  click('用 USB 改')
  await waitFor(() => expect(onDone).toHaveBeenCalledWith('已写进盒子，盒子正在重启', { pending: false, written: 9 }), wait)
  expect(steps.length).toBeGreaterThan(1)
  expect(steps.every(([kept]) => kept)).toBe(true)
  expect(await radios()).toBe('False False False')
  expect(await saved()).toMatchObject({ primary: 'LTE', backup: true, wifi: { ssid: '示例果园2', password: SECRET } })
  expect(unhex((await box.snapshot()).files['device_config.py'])).toContain(SECRET)
  expect(seenByFirmware()).toBe('True True')
  expect(await resets()).toBe(1)
}, 30000)

it('盒子正在换回旧程序，断电留下了临时记录：只删临时记录再重启，才换得完', async () => {
  await inBox('2.5.0-ed2')
  firmware(box.root, 'm.rollback()')
  const before = (await box.snapshot()).files
  const litter = `for n in 'ab':\n f=open('/ed1/state/records/config.'+n+'.tmp','w'); f.write('half'); f.close()`
  for (const Dialog of [BoxNetworkDialog, BoxProgramDialog]) {
    await box.run(litter)
    expect(() => firmware(box.root, 'm.trial_boot()')).toThrow()
    const view = show(Dialog), count = await resets()
    if (Dialog === BoxProgramDialog) { await screen.findByText('2.3.0-ed2 → 2.5.0-ed2'); click('连接盒子并换程序') }
    else {
      fireEvent.change(screen.getByLabelText(/^WiFi 名称/), { target: { value: '示例果园2' } })
      fireEvent.change(screen.getByLabelText('WiFi 密码'), { target: { value: SECRET } })
      click('用 USB 改')
    }
    expect(await screen.findByText(/盒子正在(换回旧程序|试另一版程序)/, undefined, wait)).toBeVisible()
    await waitFor(async () => expect(await resets()).toBe(count + 1), wait)
    expect((await box.snapshot()).files).toEqual(before)
    view.unmount()
  }
  firmware(box.root, 'm.trial_boot(); m.mark_healthy()')
  expect(boots(box.root)).toBe('2.3.0-ed2 HEALTHY')
}, 60000)

it('只用 WiFi，上次 4G 写到一半：旧程序的 WiFi 和联网设置一起改，换了新程序也不会去用 4G', async () => {
  await box.run(`f=open('/network_settings.json','w'); f.write('{}'); f.close()`)
  expect(await onlyWifi()).toBe(true)
  expect(await resets()).toBe(1)
}, 30000)
