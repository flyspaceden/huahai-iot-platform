import type { Station } from './types'

/** 跨公司的列表里给基地起名：两家公司的基地同名时带上公司，不然分不清。 */
export function baseLabel(station: Station, stations: readonly Station[]): string {
  return stations.some(other => other !== station && other.name === station.name) ? `${station.name}（${station.organization}）` : station.name
}
