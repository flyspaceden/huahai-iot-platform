// 塘档案、地块、塘图识别结果共用：读全目录、同一套筛选排序、翻到指定的一行。
import { useEffect, useState } from 'react'
import { compareValues, timeValue, type FilterSpec, type ListView, type SortSpec } from './design'
import type { FarmPage } from './farmTypes'

export interface RegistryUnit { unit_id: string; station_id: string; group_id: string; unit_type: string; name: string; code?: string | null; area_value: string | null; area_unit: string | null; status: string; created_at?: string }
export interface RegistryParents { stations: { station_id: string; name: string }[]; groups: { group_id: string; station_id: string; name: string }[] }

/** 目录接口混着塘、地块、鸡舍，也只能按游标读：全部读完再挑出要的一类，不然搜索和筛选会漏。 */
export async function readAllUnits<T extends RegistryUnit>(read: (query: string) => Promise<FarmPage<T>>, type: string, alive: () => boolean): Promise<T[]> {
  const rows = new Map<string, T>(), seen = new Set<string>()
  let cursor = ''
  do {
    const page = await read('/units?limit=200' + (cursor && '&cursor=' + encodeURIComponent(cursor)))
    if (!alive()) return []
    if (!Array.isArray(page?.items) || typeof page.has_more !== 'boolean' || (page.has_more && (!page.next_cursor || seen.has(page.next_cursor)))) throw new Error('目录没有读全，请重试。')
    page.items.forEach(row => { if (row.unit_type === type) rows.set(row.unit_id, row) })
    cursor = page.has_more ? page.next_cursor! : ''
    seen.add(cursor)
  } while (cursor)
  return [...rows.values()]
}

// 塘按塘号认，地块列表只写名称
const shownName = (row: RegistryUnit) => (row.unit_type === 'POND' && row.code) || row.name
/** 在用的在前，同状态按显示的名称排。 */
export const unitOrder = <T extends RegistryUnit>(rows: T[]) => [...rows].sort((a, b) => Number(a.status !== 'ACTIVE') - Number(b.status !== 'ACTIVE') || compareValues(shownName(a), shownName(b), 'asc'))
// 单位不同也能比大小：都折成亩
const MU: Record<string, number> = { 亩: 1, 公顷: 15, 平方米: 0.0015 }
const areaMu = (row: RegistryUnit) => row.area_value && MU[row.area_unit ?? ''] ? Number(row.area_value) * MU[row.area_unit!] : null
export const unitSorts = <T extends RegistryUnit>(): Record<string, SortSpec<T>> => ({
  name: { label: '名称', of: shownName },
  area: { label: '面积', of: areaMu, first: 'desc' },
  created_at: { label: '建立时间', of: row => timeValue(row.created_at), first: 'desc' },
})
export function unitFilters<T extends RegistryUnit>({ stations, groups }: RegistryParents): Record<string, FilterSpec<T>> {
  const station = new Map(stations.map(row => [row.station_id, row.name])), group = new Map(groups.map(row => [row.group_id, row])), many = stations.length > 1
  return {
    ...(many ? { station: { all: '全部基地', of: (row: T) => row.station_id, text: (id: string) => station.get(id) ?? '基地未命名' } } : {}),
    group: { all: '全部管理组', of: row => row.group_id, text: id => { const found = group.get(id); return found ? [many ? station.get(found.station_id) : '', found.name].filter(Boolean).join(' / ') : '管理组未命名' } },
    status: { all: '全部', label: '状态', kind: 'chips', of: row => row.status, options: [{ value: 'ACTIVE', label: '在用' }, { value: 'INACTIVE', label: '停用' }] },
  }
}

/** 翻到某一行：被筛选挡住时先清掉筛选再翻过去。返回的函数收这一行的编号。 */
export function useShowRow<T>(list: ListView<T>, rows: readonly T[], idOf: (row: T) => string): (id: string) => void {
  const [wanted, setWanted] = useState('')
  useEffect(() => {
    if (!wanted) return
    const find = (row: T) => idOf(row) === wanted
    if (list.matched.some(find)) list.reveal(find)
    else if (list.active && rows.some(find)) { list.clear(); return } // 清掉后的下一次渲染再翻页
    setWanted('')
  })
  return setWanted
}
