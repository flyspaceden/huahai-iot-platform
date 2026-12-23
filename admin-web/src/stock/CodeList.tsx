// 一批编号：多了能搜、分页。给打印、提交用的是调用方手里的全部，这里只管看。
import type { ReactNode } from 'react'
import { EmptyState, ListBar, Pagination, useListView } from '../design'

/** 不超过这么多时一眼看得完，不放搜索。 */
const FEW = 20
export function CodeList<T>({ items, text, note, children }: { items: readonly T[]; text: (item: T) => Array<string | null | undefined>; /** 编号多时写在搜索旁边 */ note?: ReactNode; children: (rows: T[]) => ReactNode }) {
  // initial：每张单、每一行都从头看，不接着上一张的搜索词。一页 100 台、一种最多 500 台，页码不会多到出现“跳到第几页”（那是个表单，不能放进核对页的表单里）
  const list = useListView(items, { id: 'stock.codes', size: 100, sizes: [100], initial: {}, text })
  return <div className="ds-list" ref={list.anchor}>
    {items.length > FEW && <ListBar list={list} label="编号" unit="台" search="编号">{note}</ListBar>}
    {list.count ? children(list.rows) : list.active && <EmptyState compact title="没有这个编号" />}
    <Pagination className="stock-pager" label="编号" unit="台" page={list.page} pageSize={list.size} total={list.total} onPage={list.setPage} />
  </div>
}
