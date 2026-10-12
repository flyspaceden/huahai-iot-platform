import { expect, it } from 'vitest'
import { channelIdentity } from './channelIdentity'

it('distinguishes identical probes and bus addresses on different gateways', () => {
  const probe = {point_name:'一号塘',model_name:'pH探头',bus_id:'rs485-1',modbus_address:3,asset_id:'shared-prefix-a'}
  const a = channelIdentity({...probe,gateway_code:'GW-001',channel_id:'channel-a'})
  const b = channelIdentity({...probe,gateway_code:'GW-002',channel_id:'channel-b'})
  expect(a).not.toEqual(b)
  expect(a).toContain('GW-001')
  expect(b).toContain('GW-002')
})
