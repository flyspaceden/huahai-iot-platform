import { useState } from 'react'
import { cx } from './cx'
import { Segmented } from './Tabs'

/** 每页条数：全站列表统一这三档。 */
export const PAGE_SIZES: readonly number[] = [10, 20, 50]

/** 页码条要画的页：首页、末页、当前页左右各一页，断开处为 0。页数多时总是 7 格，连着点“下一页”按钮不挪位置。 */
export function pageItems(page: number, pages: number): number[] {
  if (pages <= 7) return Array.from({ length: pages }, (_, index) => index + 1)
  if (page <= 4) return [1, 2, 3, 4, 5, 0, pages]
  if (page >= pages - 3) return [1, 0, pages - 4, pages - 3, pages - 2, pages - 1, pages]
  return [1, 0, page - 1, page, page + 1, 0, pages]
}

export interface PaginationProps {
  /** 列表名称，用来给读屏起名，例如“预警”。 */
  label: string
  /** 从 1 开始。 */
  page: number
  pageSize: number
  /** 总条数。后端不给总数时不传，改传 hasMore，只能一页一页翻。 */
  total?: number
  hasMore?: boolean
  /** 本页实际条数：不知道总数时用来写“第 41–60 条”。 */
  count?: number
  onPage: (page: number) => void
  /** 不传就不能改每页条数。 */
  onPageSize?: (size: number) => void
  sizes?: readonly number[]
  /** 量词：条 / 台 / 张 / 人。 */
  unit?: string
  /** 正在读取：点了先不动。按钮不禁用，免得键盘焦点掉出去。 */
  busy?: boolean
  className?: string
}

const Arrow = ({ back }: { back?: boolean }) => <svg viewBox="0 0 24 24" aria-hidden="true"><path d={back ? 'm14.5 6-6 6 6 6' : 'm9.5 6 6 6-6 6'} /></svg>

/**
 * 翻页条：第几条到第几条、每页多少条、页码。最小一档就装得下全部时整条不出现。
 * 放在 .ds-list 里时吸在窗口底部，不用拉到列表末尾才能翻页。
 */
export function Pagination({ label, page, pageSize, total, hasMore = false, count, onPage, onPageSize, sizes = PAGE_SIZES, unit = '条', busy = false, className }: PaginationProps) {
  const [jump, setJump] = useState('')
  const pages = total == null ? undefined : Math.max(1, Math.ceil(total / pageSize))
  const turns = pages == null ? page > 1 || hasMore : pages > 1
  const resizable = Boolean(onPageSize) && (total == null || total > sizes[0])
  if (!turns && !(resizable && total != null)) return null

  const first = (page - 1) * pageSize + 1
  const last = total != null ? Math.min(page * pageSize, total) : count != null ? first + count - 1 : undefined
  const range = last == null || last <= first ? String(first) : `${first}–${last}`
  const go = (next: number) => { if (!busy && next !== page && next >= 1 && (pages == null || next <= pages)) onPage(next) }
  const leap = () => {
    const wanted = Number.parseInt(jump, 10)
    setJump('')
    if (pages && Number.isFinite(wanted)) go(Math.min(pages, Math.max(1, wanted)))
  }

  return (
    <nav className={cx('ds-pager', className)} aria-label={`${label}翻页`}>
      {/* 当前这一页在全部里的位置 */}
      {pages != null && pages > 1 && <span className="ds-pager__track" aria-hidden="true"><i style={{ left: `${((page - 1) / pages) * 100}%`, width: `${100 / pages}%` }} /></span>}
      <p className="ds-pager__range"><b>{range}</b>{total != null && <span>{` / ${total.toLocaleString('en-US')}`}</span>}<span>{` ${unit}`}</span></p>
      {resizable && onPageSize && (
        <div className="ds-pager__size">
          <span aria-hidden="true">每页</span>
          <Segmented label={`${label}每页条数`} value={String(pageSize)} onChange={value => onPageSize(Number(value))} options={sizes.map(size => ({ value: String(size), label: String(size) }))} />
        </div>
      )}
      {turns && (
        <div className="ds-pager__pages">
          <button type="button" className="ds-pager__step" aria-label="上一页" title="上一页" disabled={page <= 1} aria-disabled={busy || undefined} onClick={() => go(page - 1)}><Arrow back /></button>
          {pages != null ? <>
            {pageItems(page, pages).map((item, index) => item === 0
              ? <span key={`gap-${index}`} className="ds-pager__gap" aria-hidden="true">…</span>
              : <button key={item} type="button" className={cx('ds-pager__num', item === page && 'is-active')} aria-label={`第 ${item} 页`} aria-current={item === page ? 'page' : undefined} aria-disabled={(busy && item !== page) || undefined} onClick={() => go(item)}>{item}</button>)}
            {/* 手机上页码放不下，只写第几页 */}
            <span className="ds-pager__of" aria-hidden="true">{`${page} / ${pages}`}</span>
          </> : <span className="ds-pager__of ds-pager__of--always">{`第 ${page} 页`}</span>}
          <button type="button" className="ds-pager__step" aria-label="下一页" title="下一页" disabled={pages != null ? page >= pages : !hasMore} aria-disabled={busy || undefined} onClick={() => go(page + 1)}><Arrow /></button>
          {pages != null && pages > 7 && (
            // 不用 <form>：列表会放进弹窗的表单里，里面一提交，外面的也跟着提交
            <div className="ds-pager__jump">
              <input className="ds-control ds-num" inputMode="numeric" aria-label={`跳到第几页，共 ${pages} 页`} placeholder="页码" value={jump} onChange={event => setJump(event.target.value.replace(/\D/g, '').slice(0, 7))} onKeyDown={event => { if (event.key === 'Enter') { event.preventDefault(); leap() } }} />
              <button type="button" className="ds-pager__go" disabled={!jump} aria-disabled={busy || undefined} onClick={leap}>跳转</button>
            </div>
          )}
        </div>
      )}
    </nav>
  )
}
