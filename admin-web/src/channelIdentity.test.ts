import { expect, it } from 'vitest'
import { channelIdentity, metricSourceName, sensorIdentity } from './channelIdentity'

it('distinguishes identical probes and bus addresses on different gateways', () => {
  const probe = {point_name:'一号塘',model_name:'pH探头',bus_id:'rs485-1',modbus_address:3,asset_id:'shared-prefix-a'}
  const a = channelIdentity({...probe,gateway_code:'GW-001',channel_id:'channel-a'})
  const b = channelIdentity({...probe,gateway_code:'GW-002',channel_id:'channel-b'})
  expect(a).not.toEqual(b)
  expect(a).toContain('GW-001')
  expect(b).toContain('GW-002')
})

it('同一台盒子两路上都有地址 1：名称带上是哪一路；只有一路时不变', () => {
  const ports = ['rs485-1', 'rs485-2']
  const [a, b] = ports.map(bus_id => sensorIdentity({ model_name: 'pH探头', bus_id, modbus_address: 1 }, ports))
  expect(a).toContain('485 第 1 路（A1/B1） 地址 01')
  expect(b).toContain('485 第 2 路（A2/B2） 地址 01')
  expect(ports.map(bus_id => metricSourceName('水温', { bus_id, modbus_address: 1 }, ports))).toEqual(['水温（485 第 1 路 地址1）', '水温（485 第 2 路 地址1）'])
  expect(sensorIdentity({ model_name: 'pH探头', bus_id: 'rs485', modbus_address: 1 })).toContain('485 地址 01')
  expect(metricSourceName('水温', { bus_id: 'rs485-1', modbus_address: 1 })).toBe('水温（地址1）')
})
