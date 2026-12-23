// 基地、管理组、塘口地块的名单。接口按编号给，和名字没有关系；进公司时在这里排好，
// 后面所有下拉和名单都是一个基地挨着一个基地，“2号塘”在“10号塘”前面。
import { compareValues } from './design'
import type { FarmBootstrap } from './farmTypes'

type Row = Record<string, unknown>
const name = (row: Row) => String(row.name ?? '')
const byName = (a: Row, b: Row) => compareValues(name(a), name(b), 'asc')

export function orderPlaces(data: FarmBootstrap): FarmBootstrap {
  if (![data?.stations, data?.groups, data?.units].every(Array.isArray)) return data
  const stations = [...data.stations].sort(byName), place = new Map(stations.map((row, index) => [row.station_id, index]))
  const at = (row: Row) => place.get(row.station_id) ?? stations.length
  const inBase = (a: Row, b: Row) => at(a) - at(b) || byName(a, b)
  return { ...data, stations, groups: [...data.groups].sort(inBase), units: [...data.units].sort(inBase) }
}

/** 塘口地块的编号和名字；几个基地都有的名字（1号塘）后面带上基地，不然下拉里分不清。 */
export function placeNames(units: readonly Row[], stations: readonly Row[]): Array<[string, string]> {
  const bases = new Map(stations.map(row => [row.station_id, name(row)])), times = new Map<string, number>()
  for (const unit of units) times.set(name(unit), (times.get(name(unit)) ?? 0) + 1)
  return units.map(unit => [String(unit.unit_id ?? ''), times.get(name(unit))! > 1 ? `${name(unit)}（${bases.get(unit.station_id) || '基地未命名'}）` : name(unit)])
}
