import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'
import { cx, plainText, type Tone } from './cx'
import { EmptyState, ErrorState, Loading } from './EmptyState'
import { Truncate } from './Truncate'
import type { ListModel } from './useListView'

export interface TableColumn<T> {
  key: string
  /** 表头文字：不换行，过长省略并有 title。 */
  title: string
  /** 固定列宽（px 或 CSS 长度），例如操作列。 */
  width?: number | string
  /** 弹性列的最小宽度（px），默认 120。所有列宽之和就是表格最小宽度，容器更窄时表格在自己的框内横向滚动。 */
  minWidth?: number
  /** right：数字列（右对齐、等宽、不换行）。 */
  align?: 'left' | 'right'
  /** 自定义单元格内容；不提供时显示 row[key]。 */
  render?: (row: T, index: number) => ReactNode
  /** 单行省略 + title 全文（内容为文字/数字时自动处理；自定义元素请自行用 Truncate）。 */
  truncate?: boolean
}

export type TableState = 'loading' | 'error' | 'empty' | 'ready'

export interface TableProps<T> {
  columns: TableColumn<T>[]
  rows: T[]
  rowKey: keyof T | ((row: T, index: number) => string | number)
  /** 不传时：有行=ready，无行=empty。 */
  state?: TableState
  onRowClick?: (row: T, index: number) => void
  emptyText?: string
  /** 空状态下的补充说明或操作。 */
  emptyAction?: ReactNode
  errorText?: string
  onRetry?: () => void
  loadingText?: string
  /** 表格的读屏名称（也作为滚动区域名称：外框会成为 role=region）。 */
  caption?: string
  /**
   * 只给 <table> 本身起读屏名称（aria-label），外框不成为 region。
   * 用于外层已有同名 region 的场景（例如 <section aria-label="公司成员"> 里的成员表）。
   */
  label?: string
  /** 设置后表格在框内纵向滚动，表头吸顶。 */
  maxHeight?: number | string
  /** 长列表：list.sorts 里有的列（按列的 key 对上）表头可以点着排序；换页时标成正在读取。 */
  list?: Pick<ListModel, 'sorts' | 'sort' | 'toggleSort' | 'busy'>
  /** 行左侧 3px 色条（例如严重预警标红）。 */
  rowTone?: (row: T, index: number) => Tone | undefined
  className?: string
}

const DEFAULT_MIN_WIDTH = 120

function cssLength(value: number | string): string {
  return typeof value === 'number' ? `${value}px` : value
}

/** 表格最小宽度：固定列按其宽度（非 px 的长度按 minWidth 估计），弹性列按 minWidth。 */
function tableMinWidth<T>(columns: TableColumn<T>[]): number {
  return columns.reduce((sum, column) => sum + (typeof column.width === 'number' ? column.width : column.minWidth ?? DEFAULT_MIN_WIDTH), 0)
}

function cellValue<T>(row: T, column: TableColumn<T>, index: number): ReactNode {
  if (column.render) return column.render(row, index)
  const raw = (row as Record<string, unknown>)[column.key]
  if (raw == null) return ''
  return typeof raw === 'string' || typeof raw === 'number' ? raw : String(raw)
}

/** 容器当前是否需要横向滚动（随容器尺寸变化更新）。 */
function useHorizontalScroll(ref: { current: HTMLElement | null }): boolean {
  const [scrolls, setScrolls] = useState(false)
  useEffect(() => {
    const node = ref.current
    if (!node) return
    const measure = () => setScrolls(node.scrollWidth > node.clientWidth + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    if (node.firstElementChild) observer.observe(node.firstElementChild)
    return () => observer.disconnect()
  }, [ref])
  return scrolls
}

/** 可排序的表头：没排到它时两个小箭头都淡，排到时亮一个。 */
function SortHead({ title, dir, onClick }: { title: string; dir?: 'asc' | 'desc'; onClick: () => void }) {
  return (
    <button type="button" className={cx('ds-sort', dir && 'is-active')} onClick={onClick}>
      <Truncate text={title} />
      <svg viewBox="0 0 10 14" aria-hidden="true"><path className={dir === 'asc' ? 'is-on' : undefined} d="M5 1.5 8.5 5.5h-7z" /><path className={dir === 'desc' ? 'is-on' : undefined} d="M5 12.5 1.5 8.5h7z" /></svg>
    </button>
  )
}

const INTERACTIVE = 'a, button, input, select, textarea, label, summary, [role="button"], [role="switch"], [role="checkbox"]'

/**
 * 数据表：外层容器自己横向滚动（页面不出现横向滚动条），固定布局 + 列宽；
 * 表头吸顶；数字列右对齐等宽；加载/出错/空三态都保留表头。
 */
export function Table<T>({ columns, rows, rowKey, state, onRowClick, emptyText = '暂无数据', emptyAction, errorText = '数据读取失败，请稍后重试。', onRetry, loadingText = '正在加载…', caption, label, maxHeight, list, rowTone, className }: TableProps<T>) {
  const effective: TableState = state ?? (rows.length === 0 ? 'empty' : 'ready')
  const keyOf = (row: T, index: number) => (typeof rowKey === 'function' ? rowKey(row, index) : String(row[rowKey]))
  const wrapStyle: CSSProperties | undefined = maxHeight != null ? { maxHeight: cssLength(maxHeight) } : undefined

  const wrapRef = useRef<HTMLDivElement>(null)
  const scrollsX = useHorizontalScroll(wrapRef)

  const activate = (event: MouseEvent<HTMLTableRowElement> | KeyboardEvent<HTMLTableRowElement>, row: T, index: number) => {
    const target = event.target as HTMLElement
    // React 事件会穿过 portal 冒泡：行内打开的对话框/抽屉里的点击不在这一行的 DOM 里，忽略
    if (!event.currentTarget.contains(target)) return
    // 行内的按钮/链接/输入框自己处理点击，不触发整行点击
    const interactive = target.closest(INTERACTIVE)
    if (interactive && interactive !== event.currentTarget && event.currentTarget.contains(interactive)) return
    onRowClick?.(row, index)
  }

  let body: ReactNode
  if (effective === 'ready') {
    body = rows.map((row, index) => (
      <tr
        key={keyOf(row, index)}
        data-tone={rowTone?.(row, index)}
        className={onRowClick ? 'is-clickable' : undefined}
        tabIndex={onRowClick ? 0 : undefined}
        onClick={onRowClick ? event => activate(event, row, index) : undefined}
        onKeyDown={onRowClick ? event => {
          if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return
          event.preventDefault()
          activate(event, row, index)
        } : undefined}
      >
        {columns.map(column => {
          const content = cellValue(row, column, index)
          const text = plainText(content)
          return (
            <td key={column.key} className={cx(column.align === 'right' && 'ds-cell--right', column.truncate && 'ds-cell--clip')}>
              {column.truncate && text != null ? <Truncate text={text} /> : content}
            </td>
          )
        })}
      </tr>
    ))
  } else {
    const stateView = effective === 'loading'
      ? <Loading compact label={loadingText} />
      : effective === 'error'
        ? <ErrorState compact title="读取失败" message={errorText} onRetry={onRetry} />
        : <EmptyState compact title={emptyText} action={emptyAction} />
    body = <tr className="ds-table__state"><td colSpan={Math.max(1, columns.length)}>{stateView}</td></tr>
  }

  return (
    <div
      ref={wrapRef}
      className={cx('ds-table-wrap', className)}
      style={wrapStyle}
      role={caption ? 'region' : undefined}
      aria-label={caption}
      // 只有真的需要横向滚动时才成为键盘可达的滚动区，避免多出无意义的 Tab 停留
      tabIndex={scrollsX ? 0 : undefined}
    >
      <table className="ds-table" style={{ minWidth: tableMinWidth(columns) }} aria-busy={effective === 'loading' || list?.busy || undefined} aria-label={caption ? undefined : label}>
        {caption && <caption className="ds-visually-hidden">{caption}</caption>}
        <colgroup>
          {columns.map(column => <col key={column.key} style={column.width != null ? { width: cssLength(column.width) } : undefined} />)}
        </colgroup>
        <thead>
          <tr>
            {columns.map(column => {
              const dir = list?.sort?.key === column.key ? list.sort.dir : undefined
              return (
                <th key={column.key} scope="col" className={column.align === 'right' ? 'ds-cell--right' : undefined} aria-sort={dir && (dir === 'asc' ? 'ascending' : 'descending')}>
                  {list?.sorts.some(sort => sort.key === column.key) ? <SortHead title={column.title} dir={dir} onClick={() => list.toggleSort(column.key)} /> : <Truncate text={column.title} />}
                </th>
              )
            })}
          </tr>
        </thead>
        <tbody>{body}</tbody>
      </table>
    </div>
  )
}
