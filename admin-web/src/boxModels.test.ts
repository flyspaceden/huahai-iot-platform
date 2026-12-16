import { expect, it } from 'vitest'
import { bundlesFor, legacyEd1, matchModel, modelSummary } from './boxModels'
import { ED1, ED2 } from './test/boxModelFixtures'


it('盒子自报的字符串要和名单整串相等', () => {
  expect(matchModel(ED2.uname_machine, [ED1, ED2])).toBe(ED2)
  expect(matchModel(ED2.uname_machine + ' ', [ED1, ED2])).toBeNull()
  expect(matchModel('HaaS506-ED2 module V0.1.2 NONE with ESP32S31', [ED1, ED2])).toBeNull()
  // 旧后端不返回型号信息：空字符串不能互相对上
  expect(matchModel('', [{ ...ED2, uname_machine: '' }])).toBeNull()
})
it('只有 ED1 V2 能在名单外按原来的判断继续，且不带自报字符串', () => {
  expect(legacyEd1('HaaS506-ED1 module V2.1.6 build 7 with ESP32S3')).toMatchObject({ hardware: 'ED1-V2', vendor_firmware: '2.1.6', network_mode: 'LTE', uname_machine: '' })
  expect(legacyEd1(ED2.uname_machine)).toBeNull()
  expect(legacyEd1('HaaS506-ED1 module V1.0 with ESP32S3')).toBeNull()
})
it('型号说明取自名单；安装包只留同型号同厂家固件的', () => {
  expect(modelSummary(ED1)).toBe('ED1 V2（4G，485 × 1）')
  expect(modelSummary(ED2)).toBe('ED2 V1（WiFi，485 × 2）')
  expect(bundlesFor(ED2, [ED1, ED2, { ...ED2, vendor_firmware: '0.1.2' }])).toEqual([ED2])
})
