// 后端分页的长列表：网页只拿眼前这一页，搜索、筛选、排序、翻页都交给接口。
// 和 useListView 给出同一个形状（ListModel），工具条和翻页条不用分两种写法。
import { useCallback, useEffect, useRef, useState } from 'react'
import { filterName, timePresets, useListState, type ListModel, type ListOption, type ListSort, type ListStateOptions, type SortDir } from './useListView'

export interface ServerQuery {
  /** 搜索词，已去掉两头空格。 */
  q: string
  /** 每个筛选选了什么，没选的是空字符串；时间筛选用 timeRange 换成起止。 */
  filters: Record<string, string>
  sort: ListSort | null
  limit: number
  /** 从第几条开始（0 起）；给总数的接口用它。 */
  offset: number
  /** 只有游标的接口用它：第一页为 undefined。 */
  cursor?: string
  signal: AbortSignal
}
export interface ServerPage<T> {
  items: T[]
  /** 符合条件的总数；接口给不出时不写。 */
  total?: number | null
  next_cursor?: string | null
  has_more?: boolean
}
type RowOf<P> = P extends { items: ReadonlyArray<infer T> } ? T : never

export interface ServerListSpec<P extends ServerPage<unknown>> extends Omit<ListStateOptions, 'first'> {
  load: (query: ServerQuery) => Promise<P>
  /** options 写成函数时跟着别的筛选变，例如选了基地，塘口只列这个基地的；已选的那一项不在里面了就当没选。 */
  filters?: Record<string, { all: string; label?: string; kind?: 'chips' | 'select' | 'time'; options?: readonly ListOption[] | ((chosen: Record<string, string>) => readonly ListOption[]) }>
  sorts?: Record<string, { label: string; first?: SortDir }>
  natural?: string
  /** 接口只会给下一页的游标、不认第几条：只能一页一页翻。 */
  cursorOnly?: boolean
  /** 变了就重读眼前这一页，例如保存完加一；只传数字或文字。 */
  refresh?: number | string
  /** 每隔多少毫秒自动重读眼前这一页；窗口不在前台时不读。 */
  every?: number
  /** 先不读（例如还没选公司）。 */
  off?: boolean
  /** 出错时写给用户看的话。 */
  message?: (error: unknown) => string
}
export interface ServerList<P extends ServerPage<unknown>> extends ListModel {
  rows: Array<RowOf<P>>
  /** 第一次读：loading / error；之后换页、换条件时旧的行留着，看 busy 和 failed。 */
  state: 'loading' | 'error' | 'empty' | 'ready'
  error: unknown
  /** 接口最近一次的原始返回，拿附带的统计用。 */
  data: P | undefined
  /** 重读眼前这一页。 */
  reload: () => void
  /** 就地改眼前的行，例如标成已处理；下次读到的以接口为准。 */
  patch: (change: (rows: Array<RowOf<P>>) => Array<RowOf<P>>) => void
}

const SEARCH_WAIT = 300
/** 登录失效、没有权限、已经不在了：眼前的内容也不该再留着。 */
const refused = (error: unknown) => typeof error === 'object' && error !== null && 'status' in error && [401, 403, 404].includes(Number(error.status))

export function useServerList<P extends ServerPage<unknown>>(spec: ServerListSpec<P>): ServerList<P> {
  const { filters = {}, sorts = {}, off = false, every, refresh } = spec
  const state = useListState({ ...spec, first: Object.fromEntries(Object.entries(sorts).map(([key, sort]) => [key, sort.first ?? 'asc'])) })
  const { page, size, sort, setPage } = state
  const place = `${spec.id}|${spec.scope ?? ''}`
  // 打字时等停下来再搜；清空立刻生效
  const query = state.query.trim()
  const [settled, settle] = useState(query)
  const typing = query !== settled
  useEffect(() => {
    if (!typing) return
    const timer = window.setTimeout(() => settle(query), query ? SEARCH_WAIT : 0)
    return () => window.clearTimeout(timer)
  }, [query, typing])

  const picked = Object.fromEntries(Object.keys(filters).map(key => [key, state.filters[key] ?? '']))
  const options = Object.fromEntries(Object.entries(filters).map(([key, { kind, options }]) => [key, kind === 'time' ? timePresets : typeof options === 'function' ? options(picked) : options ?? []]))
  const chosen = Object.fromEntries(Object.entries(filters).map(([key, filter]) => [key, typeof filter.options === 'function' && !options[key].some(option => option.value === picked[key]) ? '' : picked[key]]))
  // about：这一次查的是什么（不含第几页）；换了它，走过的游标就作废
  const about = JSON.stringify([place, settled, chosen, sort, size])
  const [loaded, setLoaded] = useState<{ place: string; about: string; page: number; data: P }>()
  const [trouble, setTrouble] = useState<{ about: string; page: number; error: unknown }>()
  const [round, setRound] = useState(0)
  const everything = useRef<{ place: string; total: number }>(undefined)
  const trail = useRef<{ about: string; after: Array<string | undefined> }>({ about, after: [undefined] })
  if (trail.current.about !== about) trail.current = { about, after: [undefined] }
  const reading = useRef<AbortController>(undefined)
  const now = useRef({ spec, place, about, page, size, sort, chosen, settled })
  now.current = { spec, place, about, page, size, sort, chosen, settled }

  const read = useCallback((quiet: boolean) => {
    const ask = now.current, control = new AbortController(), cursor = trail.current.after[ask.page - 1]
    // 只有游标的接口跳不到中间：没走到过那一页（刷新后想回第 3 页）就从头开始
    if (ask.spec.cursorOnly && ask.page > 1 && !cursor) { setPage(1); return }
    reading.current?.abort()
    reading.current = control
    const stale = () => control.signal.aborted || now.current.about !== ask.about || now.current.page !== ask.page
    ask.spec.load({ q: ask.settled, filters: ask.chosen, sort: ask.sort, limit: ask.size, offset: (ask.page - 1) * ask.size, cursor, signal: control.signal }).then(data => {
      if (stale()) return
      // 处理掉几条后这一页可能已经不存在：直接去现在的最后一页，中间不闪“没有内容”。
      // 看总数、不看这一页有没有行：没权限的行只给数目，整页都可能是空的
      if (data.total != null && ask.page > 1 && (ask.page - 1) * ask.size >= data.total) { setPage(Math.max(1, Math.ceil(data.total / ask.size))); return }
      if (trail.current.about === ask.about) trail.current.after[ask.page] = data.next_cursor ?? undefined
      setTrouble(undefined)
      setLoaded({ place: ask.place, about: ask.about, page: ask.page, data })
    }, error => {
      if (stale()) return
      if (refused(error)) { everything.current = undefined; setLoaded(undefined) }
      // 自动刷新没读到不打扰：眼前的内容还在，下次再试
      else if (quiet) return
      setTrouble({ about: ask.about, page: ask.page, error })
    }).finally(() => { if (reading.current === control) reading.current = undefined })
  }, [setPage])

  useEffect(() => {
    if (off || typing) return
    setTrouble(undefined)
    read(false)
  }, [about, page, refresh, round, off, typing, read])
  useEffect(() => () => reading.current?.abort(), [])
  useEffect(() => {
    if (off || !every) return
    const timer = window.setInterval(() => { if (!reading.current && document.visibilityState !== 'hidden') read(true) }, every)
    return () => window.clearInterval(timer)
  }, [off, every, read])

  // 换了公司或基地，上一家的行一眼都不露
  const mine = loaded?.place === place ? loaded : undefined
  const failed = trouble?.about === about && trouble.page === page ? trouble : undefined
  const rows = (mine?.data.items ?? []) as Array<RowOf<P>>, total = mine?.data.total ?? undefined
  const active = query !== '' || Object.values(chosen).some(Boolean)
  const settledIn = mine?.about === about && mine.page === page && !typing
  if (settledIn && !active && total != null) everything.current = { place, total }
  const again = () => {
    // 游标可能已经失效（权限变了、数据变了）：重试从第一页开始
    if (failed && spec.cursorOnly) { trail.current = { about, after: [undefined] }; if (page > 1) { setPage(1); return } }
    setRound(value => value + 1)
  }

  return {
    ...state, rows, count: rows.length, total, all: everything.current?.place === place ? everything.current.total : undefined,
    hasMore: total != null ? page * size < total : Boolean(mine?.data.has_more ?? mine?.data.next_cursor),
    filters: Object.entries(filters).map(([key, filter]) => ({
      key, all: filter.all, label: filter.label ?? filterName(filter.all), kind: filter.kind ?? 'select', options: [...options[key]],
      value: chosen[key], set: value => state.setFilter(key, value),
    })),
    sorts: Object.entries(sorts).map(([key, item]) => ({ key, label: item.label, first: item.first ?? 'asc' })), natural: spec.natural,
    active, busy: Boolean(mine) && !off && !failed && !settledIn,
    state: failed ? 'error' : !mine ? 'loading' : rows.length ? 'ready' : 'empty', error: failed?.error,
    failed: failed && (spec.message?.(failed.error) ?? (failed.error instanceof Error && failed.error.message ? failed.error.message : '没有读取成功，请稍后重试')),
    retry: again, reload: again, data: mine?.data,
    patch: change => setLoaded(value => value && { ...value, data: { ...value.data, items: change(value.data.items as Array<RowOf<P>>) } }),
  }
}
