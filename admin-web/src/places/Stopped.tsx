// 已停用的基地、塘、地块：收在列表底部，点开才看；多了也翻页。
import { useState, type ReactNode } from 'react'
import { Button, ListFrame, useListView } from '../design'

export default function Stopped<T>({ id, scope, name, unit, items, children }: { id: string; scope: string; /** “已停用的基地” */ name: string; unit: string; items: T[]; children: (items: T[]) => ReactNode }) {
  const [open, setOpen] = useState(false)
  const list = useListView(items, { id, scope })
  if (!items.length) return null
  return <div className="places-stopped">
    <Button variant="text" aria-expanded={open} onClick={() => setOpen(value => !value)}>{`${open ? '收起' : '看'}${name}（${items.length}）`}</Button>
    {/* 搜索用上面那一个，这里不再摆工具条 */}
    {open && <ListFrame list={{ ...list, all: 0 }} label={name} unit={unit}><ul className="places-rows">{children(list.rows)}</ul></ListFrame>}
  </div>
}
