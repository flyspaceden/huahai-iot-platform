import { expect, it } from 'vitest'
import { busCountFrom, busName, emptyConfiguration, soleBus } from './busName'

it('机身上印什么就叫什么；只有一路的盒子不管总线叫什么都显示“485”', () => {
  expect(busName('rs485-1', 2)).toBe('485 第 1 路（A1/B1）')
  expect(busName('rs485-2', 2)).toBe('485 第 2 路（A2/B2）')
  expect(busName('field-bus', 2)).toBe('field-bus')
  expect(busName('rs485-1', 1)).toBe('485')
  expect(busName('rs485', 1)).toBe('485')
})

it('空配置按服务端给的几路建；旧后端不给时按一路', () => {
  const two = emptyConfiguration('node', ['rs485-1', 'rs485-2'])
  expect(two).toEqual({ node_id: 'node', devices: [], buses: ['rs485-1', 'rs485-2'].map(bus_id => ({ bus_id, baudrate: 9600, data_bits: 8, parity: 'N', stop_bits: 1 })) })
  expect(soleBus(two)).toBe('')
  const old = emptyConfiguration('node', undefined)
  expect(old.buses.map(bus => bus.bus_id)).toEqual(['rs485-1'])
  expect(soleBus(old)).toBe('rs485-1')
  expect(soleBus(emptyConfiguration('node', ['rs485']))).toBe('rs485')
})

it('资料里没有几路时按出现过的推算', () => {
  expect(busCountFrom('rs485')).toBe(1)
  expect(busCountFrom('rs485-1', ['rs485-1', undefined, ''])).toBe(1)
  expect(busCountFrom('rs485-1', ['rs485-2'])).toBe(2)
  expect(busCountFrom('rs485-2')).toBe(2)
  // 一路的盒子，旧记录里叫过另一个名字，也还是一路
  expect(busCountFrom('rs485', ['rs485-1'])).toBe(1)
})
