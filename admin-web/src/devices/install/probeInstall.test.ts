// 加探头的两条后台路：有设置权限的存整份设置，只有加探头权限的走首次配置。
import { webcrypto } from 'node:crypto'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { equipmentAccess, ids, ownerAccess, reading } from '../../test/devicesMock'
import { probeServer } from '../../test/probeInstallServer'
import { currentModels, pointName, probeInstaller, type ProbeModel } from './probeInstall'

const api = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('../../api', () => ({ adminApi: { mode: 'api', ...api } }))
let server: ReturnType<typeof probeServer>
beforeEach(() => {
  vi.stubGlobal('crypto', webcrypto)
  server = probeServer()
  api.read.mockReset().mockImplementation(server.read); api.mutate.mockReset().mockImplementation(server.mutate)
})
afterEach(() => vi.unstubAllGlobals())

const ROUTES = [['存整份设置', ownerAccess], ['首次配置', equipmentAccess]] as const
const OFFLINE = { reasonCode: 'ADMIN_NETWORK_UNAVAILABLE' }
function start(access: typeof ownerAccess) {
  const client = { request: async () => server.answers(), organizationPath: (_: string, path: string) => path }
  // 塘上下文另有测试，这里直接接到假后台
  const pond = { read: api.read, mutate: api.mutate, assert: () => undefined }
  return probeInstaller(access(), server.state.detail, { client: client as never, org: ids.org, api: pond as never })
}
const steps = () => server.state.calls.map(call => call.step)
async function draft(installer: ReturnType<typeof start>, address = 5, id = 'water-a') {
  const model = (await installer.options()).models.find(item => item.template_id === id)!
  return { model, busId: 'rs485-1', address }
}

it.each(ROUTES)('%s：型号、哪几路、占用的地址给得一样', async (_, access) => {
  const options = await start(access).options()
  expect(options).toMatchObject({ readiness: 'READY', applied: true, ports: [{ bus_id: 'rs485-1', standard: true, used: [{ address: 1, name: '水质探头', enabled: true }] }] })
  expect(options.models.find(model => model.template_id === 'ph-b')).toMatchObject({ display_name: 'pH 电极', use_kind: 'WATER', factory_address: 1, address_profile: 'LD758C_ID_0064_V1', platform: true })
  expect(options.configuration.devices.map(device => [device.bus_id, device.modbus_address])).toEqual([['rs485-1', 1]])
})

it.each(ROUTES)('%s：上一份设置还没收到要等，盒子没接受要说', async (_, access) => {
  server.state.sync = 'WAITING_DEVICE'; server.state.reported = 3
  const installer = start(access)
  expect((await installer.options()).readiness).toBe('WAITING')
  server.state.detail = { ...server.state.detail, notices: [{ code: 'SETTINGS_REJECTED', text: '盒子没有接受最新设置', action: 'RESEND' }] }
  expect((await installer.options()).readiness).toBe('REJECTED')
})

it.each(ROUTES)('%s：存上以后看盒子收到没有、读到数没有', async (_, access) => {
  const installer = start(access)
  await installer.submit(await draft(installer), 'k')
  expect(server.state.calls.find(call => call.step === 'point')!.body).toMatchObject({ name: '1 号塘 水质四合一' })
  // 原来的探头留着
  expect(server.state.devices.map(device => device.modbus_address)).toEqual([1, 5])
  expect(await installer.progress()).toEqual({ applied: false, rejected: false, failedAt: null, readings: [] })
  server.apply(); server.state.timeoutAt = '2026-12-16T02:01:00Z'
  expect(await installer.progress()).toMatchObject({ applied: true, failedAt: '2026-12-16T02:01:00Z', readings: [] })
  server.state.values = true
  expect((await installer.progress()).readings).toEqual([reading({ value: 25.1 })])
})

it.each(ROUTES.flatMap(([name, access]) => (name === '首次配置' ? ['point', 'create', 'preview', 'save'] : ['point', 'preview', 'save']).map(step => [name, step, access] as const)))('%s：%s 结果不明时，原编号原内容只重发那一步', async (_, step, access) => {
  const installer = start(access), wanted = await draft(installer)
  // 存整份设置时已经存上的另有一条：会先报版本冲突
  server.state.fail[step] = { error: OFFLINE, after: !(step === 'save' && access === ownerAccess) }
  await expect(installer.submit(wanted, 'k')).rejects.toMatchObject(OFFLINE)
  await installer.submit(wanted, 'k')
  const sent = server.state.calls.filter(call => call.step === step)
  expect(sent).toHaveLength(2)
  expect(sent[1]).toEqual(sent[0])
  // 已经有结果的测点和任务不再发
  expect(steps().filter(item => item === 'point' && step !== 'point')).toHaveLength(step === 'point' ? 0 : 1)
  expect(server.state.devices).toHaveLength(2)
})

it.each(ROUTES)('%s：没存上换了地址再试，接着用建好的测点', async (_, access) => {
  const installer = start(access)
  server.state.fail.save = { error: { reasonCode: 'MODBUS_ADDRESS_CONFLICT', status: 409 } }
  await expect(installer.submit(await draft(installer), 'k')).rejects.toMatchObject({ message: expect.stringContaining('这个地址刚被别的探头用了') })
  await installer.submit(await draft(installer, 6), 'k2')
  expect(steps().filter(step => step === 'point' || step === 'create')).toEqual(access === ownerAccess ? ['point'] : ['point', 'create'])
  expect(server.state.devices.map(device => device.modbus_address)).toEqual([1, 6])
})

it('首次配置：换了型号以后，上一个任务迟到的重读不算', async () => {
  const installer = start(equipmentAccess), wanted = await draft(installer, 6, 'ph-b')
  server.state.fail.save = { error: { reasonCode: 'MODBUS_ADDRESS_CONFLICT', status: 409 } }
  await expect(installer.submit(await draft(installer), 'k')).rejects.toBeDefined()
  const gate = () => { let open!: () => void; return { wait: new Promise<void>(resolve => { open = resolve }), open } }
  const reread = gate(), preview = gate()
  api.read.mockImplementation(async (path: string) => {
    const value = await server.read(path)
    if (path.startsWith('/sensor-initializations/')) await reread.wait
    return value
  })
  api.mutate.mockImplementation(async (...args: Parameters<typeof server.mutate>) => {
    const value = await server.mutate(...args)
    if (args[0].endsWith('/preview')) await preview.wait
    return value
  })
  const late = installer.options(), sent = installer.submit(wanted, 'k2')
  await vi.waitFor(() => expect(steps().filter(step => step === 'preview')).toHaveLength(2))
  reread.open(); await late
  preview.open()
  expect(await sent).toEqual(wanted)
  expect(api.mutate.mock.calls.at(-1)![0]).toBe(`/sensor-initializations/${server.state.job!.initialization_id}/save`)
})

it.each(ROUTES)('%s：别人刚改过要重读；其实已经存上的算成功', async (_, access) => {
  const installer = start(access), wanted = await draft(installer)
  const code = access === ownerAccess ? 'CONFIG_VERSION_CONFLICT' : 'SENSOR_INITIAL_VERSION_CONFLICT'
  server.state.fail.save = { error: { reasonCode: code, status: 409 } }
  await expect(installer.submit(wanted, 'k')).rejects.toMatchObject({ reasonCode: 'VERSION_CONFLICT' })
  expect(await installer.recheck()).toBeUndefined()
  server.state.fail.save = { error: { reasonCode: code, status: 409 }, after: true }
  await expect(installer.submit(wanted, 'k2')).rejects.toMatchObject({ reasonCode: 'VERSION_CONFLICT' })
  expect(await installer.recheck()).toEqual(wanted)
})

it('存整份设置：原有探头一字不差放回，版本号就是读到的那一版', async () => {
  Object.assign(server.state.devices[0], { interval_seconds: 77, enabled: false, channels: [{ channel_id: 'old-channel', channel_key: 'oxygen', binding_revision: 3, enabled: false }] })
  server.state.revision = server.state.reported = 9
  const before = structuredClone(server.state.devices), installer = start(ownerAccess)
  await installer.submit(await draft(installer), 'k')
  const saved = server.state.calls.find(call => call.step === 'save')!.body
  expect(saved.expected_revision).toBe(9)
  expect((saved.desired as { devices: unknown[] }).devices.slice(0, -1)).toEqual(before)
  expect(server.state.devices).toHaveLength(2)
})

it('存整份设置：存上了但回应丢了，认得出已经加上的这只', async () => {
  const installer = start(ownerAccess), wanted = await draft(installer)
  server.state.fail.save = { error: OFFLINE, after: true }
  await expect(installer.submit(wanted, 'k')).rejects.toMatchObject(OFFLINE)
  await expect(installer.submit(wanted, 'k')).rejects.toMatchObject({ reasonCode: 'VERSION_CONFLICT' })
  expect((await installer.options()).added).toEqual(wanted)
  // 换了编号再试也不会加第二只
  expect(await installer.submit({ ...wanted, address: 6 }, 'k2')).toEqual(wanted)
  expect(server.state.devices).toHaveLength(2)
})

it.each(ROUTES)('%s：盒子接满了说得让现场能懂', async (_, access) => {
  const installer = start(access), wanted = await draft(installer)
  for (const reasonCode of ['DEVICE_CAPACITY_EXCEEDED', 'CHANNEL_CAPACITY_EXCEEDED', 'CONFIG_SIZE_EXCEEDED']) {
    server.state.fail.preview = { error: { reasonCode, status: 422 } }
    await expect(installer.submit(wanted, reasonCode)).rejects.toMatchObject({ message: expect.stringContaining('接到另一台盒子') })
  }
})

it('首次配置的回应对不上时不当成功，按原编号再问', async () => {
  const installer = start(equipmentAccess), wanted = await draft(installer)
  let bad = true
  api.mutate.mockImplementation(async (...args: Parameters<typeof server.mutate>) => {
    const value = await server.mutate(...args)
    if (!args[0].split('?')[0].endsWith('/save') || !bad) return value
    bad = false
    return { ...(value as object), submission: {} }
  })
  await expect(installer.submit(wanted, 'k')).rejects.toBeDefined()
  expect(await installer.submit(wanted, 'k')).toEqual(wanted)
  const saves = server.state.calls.filter(call => call.step === 'save')
  expect(saves[1]).toEqual(saves[0])
})

it('测点名称重了加“ 2”；别的同名塘占了也往后加', async () => {
  expect(pointName('1 号塘', 'PH 电极', ['1 号塘 ph 电极', '1 号塘 pH 电极 2'])).toBe('1 号塘 PH 电极 3')
  expect(pointName('长'.repeat(120), '水质四合一', [])).toHaveLength(120)
  const installer = start(ownerAccess)
  server.state.points.push('1 号塘 水质四合一')
  server.state.fail.point = { error: { reasonCode: 'POND_POINT_CONFLICT', status: 409 } }
  await installer.submit(await draft(installer), 'k')
  const points = server.state.calls.filter(call => call.step === 'point')
  expect(points.map(call => call.body.name)).toEqual(['1 号塘 水质四合一 2', '1 号塘 水质四合一 3'])
  expect(points[1].key).not.toBe(points[0].key)
})

it('同一个型号只留最新一版，公司和平台都有时只留平台的', () => {
  const model = (template_id: string, version: number, model_name: string, platform: boolean) => ({ template_id, version, model_name, manufacturer: '厂家', platform }) as ProbeModel
  expect(currentModels([model('a', 1, 'A', true), model('a', 2, 'A', true), model('mine', 1, 'a', false), model('own', 1, 'B', false)]).map(item => `${item.template_id}@${item.version}`)).toEqual(['a@2', 'own@1'])
})

it.each([
  ['PUBLISHED_TEMPLATE_UNTRUSTED', 422, /点“再发一次”/], ['TEMPLATE_PLATFORM_CONFLICT', 409, /联系平台/], ['TEMPLATE_NOT_PUBLISHED', 409, /重新选/],
  ['BASE_BOX_WEATHER_ONLY', 409, /接到塘或地块的盒子/], ['SAMPLING_INTERVAL_BELOW_PROFILE', 422, /“多久读一次”调长/],
] as const)('存不上时说清下一步：%s', async (reasonCode, status, text) => {
  for (const [, access] of ROUTES) {
    const installer = start(access), wanted = await draft(installer)
    server.state.fail.save = { error: { reasonCode, status } }
    await expect(installer.submit(wanted, reasonCode)).rejects.toMatchObject({ reasonCode, message: expect.stringMatching(text) })
  }
})
