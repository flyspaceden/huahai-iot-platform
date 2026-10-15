import { expect, it } from 'vitest'
import { cornerMonitoring, defaultMonitoring, monitoringRequest, monitoringSize, moveMonitoring, parseMonitoring, resizeMonitoring, validMonitoring } from './remoteMonitoring'
it('keeps saved coordinates inside resized and moved ranges and resets confirmation',()=>{
  const base=defaultMonitoring(111.9,21.73)
  expect(monitoringSize(base)[0]).toBeCloseTo(2,6);expect(monitoringSize(base)[1]).toBeCloseTo(2,6)
  const confirmed={...base,ownership_status:'CONFIRMED' as const}
  const moved=moveMonitoring(confirmed,10,10,111.9,21.73)
  expect(validMonitoring(moved,111.9,21.73)).toBe(true);expect(moved.ownership_status).toBe('UNCONFIRMED')
  const resized=resizeMonitoring(moved,.2,20,111.9,21.73)
  expect(validMonitoring(resized,111.9,21.73)).toBe(true)
  const corner=cornerMonitoring(resized,'ne',111.9,21.73,111.9,21.73)
  expect(validMonitoring(corner,111.9,21.73)).toBe(true)
  expect(cornerMonitoring(base,'ne',130,50,111.9,21.73)).toBe(base)
})
it('omits server metadata from writes and rejects invalid response metadata',()=>{
  const config={...defaultMonitoring(111.9,21.73),revision:5,updated_at:'2026-10-15T00:00:00Z'}
  expect(Object.keys(monitoringRequest(config)).sort()).toEqual(['bbox_wgs84','enabled','ownership_status'])
  expect(parseMonitoring(config)).toEqual(config)
  expect(parseMonitoring({...config,bbox_wgs84:[1,2,3]})).toBeUndefined()
  expect(parseMonitoring({...config,updated_at:'invalid'})).toBeUndefined()
})
