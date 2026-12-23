// 要挑的塘、盒子很多时：上面一个搜索框，列表限高滚动；十来个以内照原样全列。
import type { ReactNode } from 'react'
import './pickList.css'

/** 超过这么多个才出现搜索。 */
export const MANY = 12
const compact = (text: string) => text.replace(/\s/g, '').toLowerCase()
/** 空格隔开的几个词都要找到。 */
export const matches = (query: string, texts: ReadonlyArray<string | null | undefined>) => {
  const hay = compact(texts.filter(Boolean).join('\u0001'))
  return query.split(/\s+/).every(word => hay.includes(word.toLowerCase()))
}

export function PickSearch({ label, value, onChange }: { label: string; value: string; onChange: (value: string) => void }) {
  return <div className="ds-field"><input type="search" className="ds-control ds-input" aria-label={`搜索${label}`} placeholder={`搜索${label}`} value={value} onChange={event => onChange(event.target.value)}
    // 在弹窗的表单里按回车是找东西，不是提交
    onKeyDown={event => { if (event.key === 'Enter') event.preventDefault() }} /></div>
}

/** 搜索词由外面记着；keep：已经选中的，搜别的也留在列表里。 */
export function PickList<T>({ items, label, query, onQuery, text, keep, children }: {
  items: readonly T[]; label: string; query: string; onQuery: (value: string) => void
  text: (item: T) => ReadonlyArray<string | null | undefined>; keep?: (item: T) => boolean; children: (items: T[]) => ReactNode
}) {
  if (items.length <= MANY) return <>{children([...items])}</>
  const found = items.filter(item => matches(query, text(item)))
  const shown = items.filter(item => found.includes(item) || keep?.(item))
  return <div className="pick-list">
    <PickSearch label={label} value={query} onChange={onQuery} />
    {!found.length && <p role="status" className="devices-muted">没有找到</p>}
    {shown.length > 0 && <div className="pick-list__scroll">{children(shown)}</div>}
  </div>
}
