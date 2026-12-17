import { buildProbeDevice, changeBus, editProbeDevice, usableConfiguration, type CollectionConfig, type PhysicalSensor, type SensorTemplate } from './collectionConfig'

const template = (version = 1, metrics = [41301, 41302, 41303]): SensorTemplate => ({
  template_id: 'soil', version, source_ref: 'manual', blocks: [{ block_id: 'all', function: 3, start: 0, count: 3 }],
  outputs: metrics.map((metric_code, i) => ({ channel_key: `k${i}`, metric_code, unit: '℃', block_id: 'all', register_offset: i, data_type: 'u16', byte_order: 'AB', scale: 0.1, offset: 0, reject_negative: false })),
})
/** 第 2 个指标（k1）装的时候就没选。 */
const probe: PhysicalSensor = {
  asset_id: 'probe-a', point_id: 'point-a', bus_id: 'rs485-1', modbus_address: 1, interval_seconds: 30, enabled: true, template: template(),
  channels: ['k0', 'k1', 'k2'].map((channel_key, i) => ({ channel_id: `channel-${i}`, channel_key, binding_revision: 4 + i, enabled: i !== 1 })),
}
const other: PhysicalSensor = { ...probe, asset_id: 'probe-b', modbus_address: 2, channels: [{ channel_id: 'channel-b', channel_key: 'k0', binding_revision: 1, enabled: true }] }
const bus = (bus_id: string) => ({ bus_id, baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 })
const config: CollectionConfig = { node_id: 'node-1', buses: [bus('rs485-1'), bus('rs485-2')], devices: [probe, other] }
const edited = (change: Parameters<typeof editProbeDevice>[2], from = config) => editProbeDevice(from, 'probe-a', change)
const ids = (device: PhysicalSensor) => device.channels.map(c => c.channel_id)
const revisions = (device: PhysicalSensor) => device.channels.map(c => c.binding_revision)
const collected = (device: PhysicalSensor) => device.channels.filter(c => c.enabled).map(c => c.channel_key)

it('新探头：全部指标都采，通道编号各不相同，从第 1 版起', () => {
  const { channels: _, ...fields } = probe
  const device = buildProbeDevice({ ...fields, asset_id: 'probe-new' })
  expect(collected(device)).toEqual(['k0', 'k1', 'k2'])
  expect(revisions(device)).toEqual([1, 1, 1])
  expect(new Set(ids(device)).size).toBe(3)
  expect(collected(buildProbeDevice({ ...fields, selected: ['k2'] }))).toEqual(['k2'])
})

it.each([
  ['改地址', { address: 9 }, { modbus_address: 9 }],
  ['改一路', { bus_id: 'rs485-2' }, { bus_id: 'rs485-2' }],
])('%s：通道编号沿用，binding_revision 加一，别的探头不动', (_name, change, expected) => {
  const next = edited(change), [device] = next.devices
  expect(device).toMatchObject(expected)
  expect(ids(device)).toEqual(ids(probe))
  expect(revisions(device)).toEqual([5, 6, 7])
  expect(collected(device)).toEqual(['k0', 'k2'])
  expect(next.devices[1]).toBe(other)
  expect(config.devices[0]).toBe(probe)
})

it('改型号：指标相同的通道沿用编号并加一，没采的仍不采；换了指标的用新编号', () => {
  const device = buildProbeDevice({ ...probe, template: template(2, [41301, 41302, 41309]), original: probe })
  expect(ids(device).slice(0, 2)).toEqual(['channel-0', 'channel-1'])
  expect(ids(device)[2]).not.toBe('channel-2')
  expect(revisions(device)).toEqual([5, 6, 1])
  expect(collected(device)).toEqual(['k0', 'k2'])
})

it('只改间隔：binding_revision 不变，原来没采的指标仍不采', () => {
  expect(edited({ interval_seconds: 300 }).devices[0]).toEqual({ ...probe, interval_seconds: 300 })
  expect(buildProbeDevice({ ...probe, interval_seconds: 300, original: probe })).toEqual({ ...probe, interval_seconds: 300 })
})

it('停用再恢复：只动探头级的开关，通道选择不变', () => {
  const stopped = edited({ enabled: false })
  expect(stopped.devices[0]).toEqual({ ...probe, enabled: false })
  expect(edited({ enabled: true }, stopped)).toEqual(config)
})

it('收到的设置不完整就不能拿来改：空的、没有一路、探头缺字段都不行', () => {
  expect(usableConfiguration(config)).toBe(true)
  for (const value of [null, {}, { ...config, buses: [] }, { ...config, devices: [{ asset_id: 'probe-a' }] }]) expect(usableConfiguration(value)).toBe(false)
})

it('改一路的通信参数：没变就原样返回；变了只给这一路上的探头换新版本', () => {
  const two = { ...config, devices: [probe, { ...other, bus_id: 'rs485-2' }] }
  expect(changeBus(two, 'rs485-1', 9600, 'N', 1)).toBe(two)
  const next = changeBus(two, 'rs485-1', 4800, 'E', 1)
  expect(next.buses).toEqual([{ ...bus('rs485-1'), baudrate: 4800, parity: 'E' }, bus('rs485-2')])
  expect(revisions(next.devices[0])).toEqual([5, 6, 7])
  expect(next.devices[1]).toBe(two.devices[1])
})
