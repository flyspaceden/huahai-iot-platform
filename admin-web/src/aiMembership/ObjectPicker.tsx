import { useState, type ReactNode } from 'react'
import { Button, Checkbox, ListFrame, compareValues, useListView } from '../design'
import './objectPicker.css'

// 勾塘和地块（公司自己办会员、平台代办和赠送共用）：几百口塘也能搜、能翻页。
// 勾了哪些由外面拿着，搜索、翻页、“只看已选”都不改它。

export interface PickItem { id: string; name: string; type?: string; station?: string | null; hint?: ReactNode; disabled?: boolean }
/** 不超过这么多个时一眼看完，不摆工具。 */
const FEW = 5

export function ObjectPicker({ id, label, items, picked, onChange, busy = false, size }: {
  /** 列表的固定名字，记每页条数用。 */
  id: string; label: string; items: readonly PickItem[]; picked: readonly string[]; onChange: (ids: string[]) => void; busy?: boolean; size?: number
}) {
  const [only, setOnly] = useState(false)
  const chosen = new Set(picked), many = items.length > FEW
  // 只有一个基地时不提基地
  const stations = new Set(items.map(item => item.station).filter(Boolean)), sites = stations.size > 1
  // 不能勾的排在后面，其余先按基地、再按名称（2 号塘在 10 号塘前面）
  const sorted = [...items].sort((a, b) => Number(Boolean(a.disabled)) - Number(Boolean(b.disabled)) || (sites ? compareValues(a.station, b.station, 'asc') : 0) || compareValues(a.name, b.name, 'asc'))
  // 几个基地都有“1 号塘”：名单里只给重名的带上基地
  const names = new Map<string, number>()
  for (const item of items) names.set(item.name, (names.get(item.name) ?? 0) + 1)
  const fullName = (item: PickItem) => sites && item.station && names.get(item.name)! > 1 ? `${item.station} ${item.name}` : item.name
  const types = new Set(items.map(item => item.type).filter(Boolean))
  const list = useListView(only ? sorted.filter(item => chosen.has(item.id)) : sorted, {
    // initial：每次打开都从头看，不带着上次的搜索词，免得以为只有这几口塘
    id, size, initial: {}, text: item => [sites ? item.station : null, item.name],
    filters: {
      ...(sites ? { station: { all: '全部基地', of: (item: PickItem) => item.station } } : {}),
      ...(types.size > 1 ? { type: { all: '全部', label: '类型', kind: 'chips' as const, of: (item: PickItem) => item.type } } : {}),
    },
  })
  const can = list.matched.filter(item => !item.disabled), rest = can.filter(item => !chosen.has(item.id))
  const every = can.length > 0 && rest.length === 0
  const toggleAll = () => {
    const ids = new Set(can.map(item => item.id))
    onChange(every ? picked.filter(value => !ids.has(value)) : [...picked, ...rest.map(item => item.id)])
  }
  const which = list.active ? '符合条件的' : ''
  return (
    <div className="pick">
      <ListFrame list={list} label={label} unit="个" search={sites ? '名称、基地' : '名称'} always={many} empty={only ? '还没有选' : '没有可以选的'}
        end={many && <>
          <Button size="sm" disabled={busy || can.length === 0} onClick={toggleAll}>{`${every ? '取消' : '全选'}${which}（${can.length}）`}</Button>
          <Button size="sm" aria-pressed={only} variant={only ? 'primary' : undefined} onClick={() => { setOnly(!only); list.setPage(1) }}>{`只看已选（${picked.length}）`}</Button>
        </>}>
        <ul className="pick__list" aria-label={label}>{list.rows.map(item => (
          <li key={item.id} className="pick__item" data-disabled={item.disabled || undefined}>
            <Checkbox label={(sites && item.station ? `${item.station} · ` : '') + item.name + (item.type ? `（${item.type}）` : '')} hint={item.hint} checked={!item.disabled && chosen.has(item.id)} disabled={item.disabled || busy}
              onChange={event => onChange(event.target.checked ? [...picked.filter(value => value !== item.id), item.id] : picked.filter(value => value !== item.id))} />
          </li>))}</ul>
      </ListFrame>
      {/* 勾的可能在别的页：提交前一眼看全 */}
      {many && picked.length > 0 && <p className="pick__names" role="group" aria-label="已选的" tabIndex={0}><b>{`已选 ${picked.length} 个：`}</b>{sorted.filter(item => chosen.has(item.id)).map(fullName).join('、')}</p>}
    </div>
  )
}
