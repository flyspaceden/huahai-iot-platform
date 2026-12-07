// 落地“有可访问塘”的基地探测：最多 30 个候选、同时最多 3 个读取、按候选顺序裁决、确定后不再发新读取。
import { PROBE_LIMIT, PROBE_PARALLEL, resetPondProbe, stationWithPonds } from './stationScope'
import type { Station } from './types'

const station = (n: number, gatewayCount = 1): Station => ({ id: `s-${String(n).padStart(2, '0')}`, code: `S${n}`, name: `基地${n}`, organizationId: 'org', organization: '公司', status: 'ACTIVE', source: 'DEVICE', freshness: '', gatewayCount, sensorCount: 0 })
const idOf = (path: string) => new URLSearchParams(path.split('?')[1]).get('station_id')!
afterEach(() => resetPondProbe())

/** 可控的读取：记录并发数，按需让某个候选先/后返回。 */
function reader(ponds: Set<string>, delay: (id: string) => number = () => 0) {
  const calls: string[] = []
  let inFlight = 0, maxInFlight = 0
  const read = (path: string) => {
    const id = idOf(path)
    calls.push(id); inFlight += 1; maxInFlight = Math.max(maxInFlight, inFlight)
    return new Promise(resolve => setTimeout(() => { inFlight -= 1; resolve({ items: ponds.has(id) ? [{ status: 'ACTIVE' }] : [] }) }, delay(id)))
  }
  return { read, calls, max: () => maxInFlight }
}

it('12 个候选里只有第 12 个有塘：选中它（前 10 个都没塘不再放弃）', async () => {
  const stations = Array.from({ length: 12 }, (_, i) => station(i + 1))
  const r = reader(new Set(['s-12']))
  expect(await stationWithPonds(stations, stations[0], 'gateways', r.read, 'u')).toBe('s-12')
  expect(r.calls).toHaveLength(12)
  expect(r.max()).toBeLessThanOrEqual(PROBE_PARALLEL)
})

it('同时最多读 3 个；最多看 30 个候选，都没塘时返回 null', async () => {
  const stations = Array.from({ length: 35 }, (_, i) => station(i + 1))
  const r = reader(new Set(), id => Number(id.slice(2)) % 4)
  expect(await stationWithPonds(stations, stations[0], 'gateways', r.read, 'u')).toBeNull()
  expect(PROBE_LIMIT).toBe(30)
  expect(r.calls).toHaveLength(30)
  expect(r.max()).toBe(3)
})

it('按候选顺序裁决：靠前的候选有塘时优先，即使靠后的先返回', async () => {
  const stations = Array.from({ length: 5 }, (_, i) => station(i + 1))
  // 第 2、3 个都有塘；第 3 个先返回，第 2 个慢
  const r = reader(new Set(['s-02', 's-03']), id => (id === 's-02' ? 30 : 1))
  expect(await stationWithPonds(stations, stations[0], 'gateways', r.read, 'u')).toBe('s-02')
})

it('确定最靠前的有塘基地后不再发新的读取', async () => {
  const stations = Array.from({ length: 20 }, (_, i) => station(i + 1))
  const r = reader(new Set(['s-01']))
  expect(await stationWithPonds(stations, stations[0], 'gateways', r.read, 'u')).toBe('s-01')
  expect(r.calls.length).toBeLessThanOrEqual(PROBE_PARALLEL)
})

it('读不到的候选只跳过；同一批候选本会话只探测一次', async () => {
  const stations = Array.from({ length: 4 }, (_, i) => station(i + 1))
  const calls: string[] = []
  const read = async (path: string) => { const id = idOf(path); calls.push(id); if (id === 's-01') throw new Error('HTTP_403'); return { items: id === 's-03' ? [{ status: 'ACTIVE' }] : [] } }
  expect(await stationWithPonds(stations, stations[0], 'gateways', read, 'u')).toBe('s-03')
  const before = calls.length
  expect(await stationWithPonds(stations, stations[0], 'gateways', read, 'u')).toBe('s-03')
  expect(calls).toHaveLength(before)
})

it('只有地块的基地不当作“有塘”：跳过它落到有塘口的基地；旧后台不带类型的按塘口', async () => {
  const stations = [station(1), station(2), station(3)]
  const items: Record<string, unknown[]> = {
    's-01': [{ status: 'ACTIVE', unit_type: 'FIELD' }],
    's-02': [{ status: 'ACTIVE', unit_type: 'FIELD' }, { status: 'ACTIVE', unit_type: 'POND' }],
    's-03': [{ status: 'ACTIVE' }],
  }
  const read = (path: string) => Promise.resolve({ items: items[idOf(path)] })
  expect(await stationWithPonds(stations, stations[0], 'gateways', read, 'u')).toBe('s-02')
  resetPondProbe()
  expect(await stationWithPonds([stations[0], stations[2]], stations[0], 'gateways', read, 'u')).toBe('s-03')
  resetPondProbe()
  expect(await stationWithPonds([stations[0]], stations[0], 'gateways', read, 'u')).toBeNull()
})
