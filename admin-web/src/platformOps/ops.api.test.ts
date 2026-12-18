import { readFileSync } from 'node:fs'
import { expect, it } from 'vitest'
import { ADDRESS_PROFILES } from './ops.api'

it('能改地址的几种探头：和盒子支持的一致，LD764C 是电导率', () => {
  const source = readFileSync('../src/huahai_iot/sensor_address_maintenance.py', 'utf8')
  const supported = [...source.slice(source.indexOf('PROFILES = {'), source.indexOf('\n}\n')).matchAll(/^ {4}"(\w+)": \(/gm)].map(match => match[1])
  // LD764C 的 V1 只用来看以前的记录，不能再选
  expect(Object.keys(ADDRESS_PROFILES).sort()).toEqual(supported.filter(code => code !== 'LD764C_ID_0064_V1').sort())
  expect(ADDRESS_PROFILES).toEqual({ LD758C_ID_0064_V1: 'LD758C pH 电极', LD764C_ID_0064_V2: 'LD764C 电导率', SOIL5_ID_07D0_V1: '五插针土壤探头', HK_TH_ID_000A_V1: '汇控温湿度探头' })
})
