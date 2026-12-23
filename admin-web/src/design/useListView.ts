// 长列表的统一做法：搜索 → 筛选 → 排序 → 翻页。
// useListView：数据已经在网页里（接口一次给全），在网页里筛、排、分页。
// useListState：只管“现在搜什么、筛什么、按什么排、第几页”，后端分页的列表（useServerList）也用它，两种列表的工具条和翻页条长得一样。
import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'
import { PAGE_SIZES } from './Pagination'

export type SortDir = 'asc' | 'desc'
export interface ListSort { key: string; dir: SortDir }
export interface ListOption { value: string; label: string; count?: number }

/** 工具条上的一个筛选。 */
export interface ListFilter {
  key: string
  /** 没筛时显示的文字，例如“全部基地”。 */
  all: string
  /** 读屏名称，例如“基地”。 */
  label: string
  /** chips：选项少，直接铺开；select：下拉；time：今天 / 近 7 天 / 近 30 天 / 自选日期。 */
  kind: 'chips' | 'select' | 'time'
  options: ListOption[]
  /** 不筛这一项时有多少条。 */
  count?: number
  /** 每一行都是同一项，选它和不选一样：工具条上不摆。 */
  idle?: boolean
  value: string
  set: (value: string) => void
}

/** 工具条（ListBar）和翻页条（ListPager）只认这个形状，不管数据是网页分页还是后端分页。 */
export interface ListModel {
  query: string
  setQuery: (value: string) => void
  filters: ListFilter[]
  /** 可选的排序；表格也可以直接点表头。 */
  sorts: Array<{ key: string; label: string; first: SortDir }>
  sort: ListSort | null
  setSort: (sort: ListSort | null) => void
  /** 不选排序时的顺序叫什么，例如“要处理的在前”；没有这一项时必须选一种排序。 */
  natural?: string
  /** 点一次表头：先按这一列习惯的方向排，再点反过来，第三次回到默认顺序。 */
  toggleSort: (key: string) => void
  page: number
  setPage: (page: number) => void
  size: number
  setSize: (size: number) => void
  sizes: readonly number[]
  /** 符合条件的条数；后端不给总数时为 undefined。 */
  total?: number
  /** 没筛选时一共多少条；不知道时为 undefined。 */
  all?: number
  hasMore?: boolean
  /** 本页条数。 */
  count: number
  /** 正在搜索或筛选（只改排序、翻页不算）。 */
  active: boolean
  clear: () => void
  /** 正在换页或换条件：旧的行先留着，变淡。 */
  busy?: boolean
  /** 还没读到 / 没读出来 / 本来就没有 / 有行。 */
  state: 'loading' | 'error' | 'empty' | 'ready'
  /** 没读出来的原因，配 retry。 */
  failed?: string
  retry?: () => void
  /** 放在列表外框上：翻页后回到列表开头，不用自己往上拉。 */
  anchor: RefObject<HTMLDivElement | null>
}

interface Remembered { query: string; filters: Record<string, string>; sort: ListSort | null; page: number }
export interface ListStateOptions {
  /** 列表的固定名字，用来记每页条数和离开前的位置，例如 'stock.receipts'。 */
  id: string
  /** 换了公司、基地等范围就从头开始。 */
  scope?: string
  /** 一开始按什么排；不写就是数据原来的顺序。 */
  sort?: ListSort | null
  /** 每列第一次点表头时的方向，默认从小到大。 */
  first?: Record<string, SortDir>
  size?: number
  sizes?: readonly number[]
  /** 一打开就要带上的条件（例如地址栏里的）；有它时不恢复上次离开前的位置。 */
  initial?: Partial<Remembered>
}

// 离开不久又回来（看完详情后退、点回列表）时接着原来的条件和页码；隔久了就从头开始，免得忘了自己筛过。
const KEEP_MS = 10 * 60_000
const left = new Map<string, { at: number; state: Remembered }>()
// 从别处带着条件点进来的（如“未归档照片”），那些条件还在就不记：下次从菜单进来不该还筛着
const stillBrought = (brought: Partial<Remembered> | undefined, now: Remembered) => {
  const filters = Object.entries(brought?.filters ?? {})
  return Boolean(brought?.query || filters.length) && (brought!.query ?? now.query) === now.query && filters.every(([key, value]) => now.filters[key] === value)
}
const sizeKey = (id: string) => `huahai.list.${id}.size`
let account = 0
/** 换账号、退出时：上一个人搜过什么、筛过什么，不带给下一个人；还开着的列表随后关掉也不再记。 */
export function forgetListPlaces() { left.clear(); account++ }
/** 只给测试用：连每页条数也忘掉。 */
export function forgetLists() {
  forgetListPlaces()
  try { Object.keys(window.localStorage).filter(key => /^huahai\.list\..+\.size$/.test(key)).forEach(key => window.localStorage.removeItem(key)) } catch { /* 没有本机存储就没有要忘的 */ }
}
function storedSize(id: string, sizes: readonly number[], fallback: number) {
  try {
    const value = Number(window.localStorage.getItem(sizeKey(id)))
    // 手机上一行变成一张卡片，没选过条数时一页只给 10 条
    return sizes.includes(value) ? value : window.innerWidth <= 640 && sizes.includes(10) ? Math.min(10, fallback) : fallback
  } catch { return fallback }
}

export interface ListState extends Remembered {
  size: number
  sizes: readonly number[]
  setQuery: (value: string) => void
  setFilter: (key: string, value: string) => void
  setSort: (sort: ListSort | null) => void
  toggleSort: (key: string) => void
  setPage: (page: number) => void
  setSize: (size: number) => void
  clear: () => void
  anchor: RefObject<HTMLDivElement | null>
}

export function useListState({ id, scope = '', sort = null, first, size: wantedSize = 20, sizes = PAGE_SIZES, initial }: ListStateOptions): ListState {
  const key = `${id}|${scope}`
  const fresh = (): Remembered => {
    const start = { query: '', filters: {}, sort, page: 1, ...initial }
    if (initial) return start
    const last = left.get(key)
    return last && Date.now() - last.at < KEEP_MS ? last.state : start
  }
  const [held, setHeld] = useState(() => ({ key, state: fresh() }))
  // 换公司 / 换基地：这一次渲染就用新的，不先闪一下旧条件
  const state = held.key === key ? held.state : fresh()
  if (held.key !== key) setHeld({ key, state })
  const [size, storeSize] = useState(() => storedSize(id, sizes, wantedSize))
  const anchor = useRef<HTMLDivElement>(null)

  const latest = useRef({ key, state })
  latest.current = { key, state }
  const born = useRef(account), brought = useRef(initial)
  useEffect(() => () => {
    if (born.current === account && !stillBrought(brought.current, latest.current.state)) left.set(latest.current.key, { at: Date.now(), state: latest.current.state })
  }, [])

  const update = useCallback((change: (state: Remembered) => Partial<Remembered>) => {
    setHeld(now => ({ ...now, state: { ...now.state, ...change(now.state) } }))
  }, [])
  const firstRef = useRef(first), sortRef = useRef(sort)
  firstRef.current = first
  sortRef.current = sort

  const setQuery = useCallback((query: string) => update(() => ({ query, page: 1 })), [update])
  const setFilter = useCallback((name: string, value: string) => update(now => ({ filters: { ...now.filters, [name]: value }, page: 1 })), [update])
  const setSort = useCallback((next: ListSort | null) => update(() => ({ sort: next, page: 1 })), [update])
  const toggleSort = useCallback((name: string) => update(now => {
    const start = firstRef.current?.[name] ?? 'asc', other = start === 'asc' ? 'desc' : 'asc'
    const next = now.sort?.key !== name ? { key: name, dir: start } : now.sort.dir === start ? { key: name, dir: other } as ListSort : sortRef.current?.key === name ? { key: name, dir: start } : sortRef.current
    return { sort: next, page: 1 }
  }), [update])
  const setPage = useCallback((page: number) => {
    update(() => ({ page }))
    // 列表开头已经滚到顶栏（或抽屉标题）后面时才回去；本来就看得到开头的不动
    const node = anchor.current
    if (node && node.getBoundingClientRect().top < 64) node.scrollIntoView?.({ block: 'start' })
  }, [update])
  const setSize = useCallback((next: number) => {
    try { window.localStorage.setItem(sizeKey(id), String(next)) } catch { /* 记不住只是下次用默认条数 */ }
    // 改每页条数后，原来这一页的第一条还在眼前
    update(now => ({ page: Math.floor(((now.page - 1) * size) / next) + 1 }))
    storeSize(next)
  }, [id, size, update])
  const clear = useCallback(() => update(() => ({ query: '', filters: {}, page: 1 })), [update])

  return { ...state, size, sizes, setQuery, setFilter, setSort, toggleSort, setPage, setSize, clear, anchor }
}

// ———————————————— 时间筛选 ————————————————
const DAY = 86_400_000
const CHINA = 8 * 3_600_000
/** 基地当地（东八区）的日期。 */
export const chinaDay = (ms: number) => new Date(ms + CHINA).toISOString().slice(0, 10)
const dayStart = (day: string) => Date.parse(`${day}T00:00:00+08:00`)
export const timePresets: ListOption[] = [{ value: 'today', label: '今天' }, { value: '7d', label: '近 7 天' }, { value: '30d', label: '近 30 天' }]

/**
 * 时间条件 → [从, 到)（毫秒）。条件是 today / 7d / 30d，或“2026-12-01~2026-12-20”（两头都可以空着）。
 * 近 7 天从六天前的零点算起，和日历上看到的一致。
 */
export function timeRange(value: string, now = Date.now()): { from?: number; to?: number } {
  if (!value) return {}
  const today = dayStart(chinaDay(now))
  if (value === 'today') return { from: today }
  if (value === '7d') return { from: today - 6 * DAY }
  if (value === '30d') return { from: today - 29 * DAY }
  const [start = '', end = ''] = value.split('~')
  const from = dayStart(start), to = dayStart(end)
  return { ...(Number.isFinite(from) ? { from } : {}), ...(Number.isFinite(to) ? { to: to + DAY } : {}) }
}

// ———————————————— 网页里筛、排、分页 ————————————————
const collator = new Intl.Collator('zh-CN', { numeric: true, sensitivity: 'base' })
const DIGITS = '零一二三四五六七八九'
/** “二组”“十二号塘”换成“2组”“12号塘”再比，中文数字也按大小排。 */
const numbered = (text: string) => text.replace(/([一二三四五六七八九]?)(十?)([一二三四五六七八九]?)(?=[组号塘池棚区队班期场排栋舍园片块])/g, (_, a: string, ten: string, b: string) =>
  ten ? String((DIGITS.indexOf(a) || 1) * 10 + DIGITS.indexOf(b)) : a && `${DIGITS.indexOf(a)}${b && DIGITS.indexOf(b)}`)
const compareText = (a: string, b: string) => collator.compare(numbered(a), numbered(b))
export type SortValue = string | number | null | undefined
/** 空值总排在最后；数字按大小，文字按拼音并认得“2 号塘”小于“10 号塘”、“二组”小于“十组”。 */
export function compareValues(a: SortValue, b: SortValue, dir: SortDir): number {
  const none = (value: SortValue) => value == null || value === '' || (typeof value === 'number' && Number.isNaN(value))
  if (none(a) || none(b)) return none(a) === none(b) ? 0 : none(a) ? 1 : -1
  const order = typeof a === 'number' && typeof b === 'number' ? a - b : compareText(String(a), String(b))
  return dir === 'asc' ? order : -order
}
/** 时间文字 → 毫秒，给排序用；读不懂的当作没有。 */
export function timeValue(value: string | null | undefined): number | null {
  const ms = value ? Date.parse(value) : Number.NaN
  return Number.isNaN(ms) ? null : ms
}
/** 编号 → 名称，变成下拉的选项：按名称排，和 compareValues 一个顺序。 */
export const optionsByName = (names: Iterable<readonly [string, string]>): ListOption[] => [...names].map(([value, label]) => ({ value, label })).sort((a, b) => compareText(a.label, b.label))
const compact = (text: string) => text.replace(/\s+/g, '').toLowerCase()
// 名单上打了星号的手机号（138****0000）：输入完整号码也找得到人，只对看得见的那几位
const finds = (hay: string, word: string) => hay.includes(word) || (/^\d{11}$/.test(word) && hay.includes(`${word.slice(0, 3)}****${word.slice(7)}`))

/** “全部基地” → “基地”，给读屏起名。 */
export const filterName = (all: string) => all.replace(/^全部/, '')

export interface FilterSpec<T> {
  all: string
  /** 读屏名称；不写时把“全部基地”去掉“全部”。 */
  label?: string
  /** 一行属于哪一项，可以多项；空的不列。kind=time 时返回时间文字。 */
  of: (row: T) => string | null | undefined | readonly string[]
  /** 固定的选项和顺序；不写时从数据里自动列出，按名称排。 */
  options?: ReadonlyArray<{ value: string; label: string }>
  /** 自动列出选项时的文字，默认就是值本身。 */
  text?: (value: string) => string
  kind?: 'chips' | 'select' | 'time'
}
export interface SortSpec<T> { label: string; of: (row: T) => SortValue; first?: SortDir }
export interface ListSpec<T> extends Omit<ListStateOptions, 'first'> {
  /** 不排序时的顺序叫什么（卡片列表的排序下拉里第一项），例如“要处理的在前”。 */
  natural?: string
  /** 搜索框找哪些文字；空格隔开的几个词要都找到。 */
  text?: (row: T) => ReadonlyArray<string | number | null | undefined>
  filters?: Record<string, FilterSpec<T>>
  sorts?: Record<string, SortSpec<T>>
}
export interface ListView<T> extends ListModel {
  /** 这一页要画的行。 */
  rows: T[]
  /** 符合条件的全部行（已排好序）：导出、全选、合计用。 */
  matched: T[]
  /** 翻到某一行所在的页；找不到时不动。 */
  reveal: (find: (row: T) => boolean) => void
}

const valuesOf = <T,>(spec: FilterSpec<T>, row: T): readonly string[] => {
  const value = spec.of(row)
  return value == null || value === '' ? [] : typeof value === 'string' ? [value] : value.filter(Boolean)
}
const passes = <T,>(spec: FilterSpec<T>, value: string, row: T, now: number) => {
  if (!value) return true
  if (spec.kind !== 'time') return valuesOf(spec, row).includes(value)
  const { from, to } = timeRange(value, now), at = timeValue(valuesOf(spec, row)[0])
  if (from == null && to == null) return true
  return at != null && (from == null || at >= from) && (to == null || at < to)
}

/** 网页里已有全部数据的列表。rows 还没读到时传 null / undefined。 */
export function useListView<T>(source: readonly T[] | null | undefined, spec: ListSpec<T>): ListView<T> {
  const { text, filters = {}, sorts = {} } = spec
  const state = useListState({ ...spec, first: Object.fromEntries(Object.entries(sorts).map(([key, sort]) => [key, sort.first ?? 'asc'])) })
  const rows = source ?? []
  const now = Date.now()

  const words = state.query.toLowerCase().split(/\s+/).filter(Boolean)
  const searched = words.length && text
    ? rows.filter(row => { const hay = compact(text(row).filter(part => part != null).join('\n').replace(/\n/g, '\u0001')); return words.every(word => finds(hay, word)) })
    : rows
  const entries = Object.entries(filters)
  // 选项从全部数据里来：搜索、别的筛选变了，下拉里的项目不会忽多忽少，只有数量变
  const options = Object.fromEntries(entries.map(([key, filter]) => {
    if (filter.kind === 'time') return [key, timePresets]
    if (filter.options) return [key, filter.options]
    const found = new Set(rows.flatMap(row => [...valuesOf(filter, row)]))
    return [key, optionsByName([...found].map(value => [value, filter.text?.(value) ?? value]))]
  })) as Record<string, ReadonlyArray<{ value: string; label: string }>>
  // 上次选的那一项已经不在了（换了公司、那台设备拆了）：当作没筛，不然会看到空列表
  const chosen = Object.fromEntries(entries.map(([key, filter]) => {
    const value = state.filters[key] ?? ''
    return [key, filter.kind === 'time' || options[key].some(option => option.value === value) ? value : '']
  }))
  const matched = searched.filter(row => entries.every(([key, filter]) => passes(filter, chosen[key], row, now)))
  const order = state.sort && sorts[state.sort.key]
  if (order && state.sort) {
    const { dir } = state.sort, keyed = matched.map((row, index) => ({ row, index, value: order.of(row) }))
    keyed.sort((a, b) => compareValues(a.value, b.value, dir) || a.index - b.index)
    keyed.forEach(({ row }, index) => { matched[index] = row })
  }

  const pages = Math.max(1, Math.ceil(matched.length / state.size)), page = Math.min(state.page, pages)
  const start = (page - 1) * state.size, shown = matched.slice(start, start + state.size)
  const sortList = useMemo(() => Object.entries(sorts).map(([key, sort]) => ({ key, label: sort.label, first: sort.first ?? 'asc' })), [Object.keys(sorts).join('|')]) // eslint-disable-line react-hooks/exhaustive-deps
  return {
    ...state, page, rows: shown, matched, total: matched.length, all: rows.length, count: shown.length,
    filters: entries.map(([key, filter]) => ({
      key, all: filter.all, label: filter.label ?? filterName(filter.all), kind: filter.kind ?? 'select', value: chosen[key], set: value => state.setFilter(key, value),
      idle: !filter.options && filter.kind !== 'time' && !chosen[key] && options[key].length === 1 && rows.every(row => valuesOf(filter, row).length > 0),
      count: filter.kind === 'time' ? undefined : searched.filter(row => entries.every(([other, rest]) => other === key || passes(rest, chosen[other], row, now))).length,
      // 每一项后面的数量 = 其他条件都不变时选它会看到多少条
      options: options[key].map(option => filter.kind === 'time' ? option : ({
        ...option, count: searched.filter(row => valuesOf(filter, row).includes(option.value) && entries.every(([other, rest]) => other === key || passes(rest, chosen[other], row, now))).length,
      })),
    })),
    sorts: sortList, natural: spec.natural, state: source == null ? 'loading' : matched.length ? 'ready' : 'empty',
    active: words.length > 0 || Object.values(chosen).some(Boolean),
    reveal: find => { const index = matched.findIndex(find); if (index >= 0) state.setPage(Math.floor(index / state.size) + 1) },
  }
}
