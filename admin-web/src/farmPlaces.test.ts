import { orderPlaces, placeNames } from './farmPlaces'
import type { FarmBootstrap } from './farmTypes'

it('进公司时把名单排好：基地挨着基地，塘口按名字里的数字；几个基地重名的塘带上基地', () => {
  const unit = (unit_id: string, station_id: string, name: string) => ({ unit_id, station_id, name })
  const data = orderPlaces({
    stations: [{ station_id: 'w', name: '西堤' }, { station_id: 'e', name: '东湾' }],
    groups: [{ group_id: 'g2', station_id: 'w', name: '二组' }, { group_id: 'g1', station_id: 'e', name: '一组' }],
    units: [unit('a', 'w', '1号塘'), unit('b', 'e', '10号塘'), unit('c', 'e', '2号塘'), unit('d', 'e', '1号塘')],
  } as unknown as FarmBootstrap)
  expect(data.stations.map(row => row.name)).toEqual(['东湾', '西堤'])
  expect(data.groups.map(row => row.group_id)).toEqual(['g1', 'g2'])
  expect(placeNames(data.units, data.stations)).toEqual([['d', '1号塘（东湾）'], ['c', '2号塘'], ['b', '10号塘'], ['a', '1号塘（西堤）']])
})
