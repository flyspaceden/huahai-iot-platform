import { useState, type KeyboardEvent, type ReactNode } from 'react'
import { Button } from './Button'
import { cx } from './cx'
import { EmptyState, ErrorState, Loading } from './EmptyState'
import { Pagination } from './Pagination'
import { Segmented } from './Tabs'
import type { ListFilter, ListModel } from './useListView'

/** 列表不超过这么多行、又没在筛选时，一眼就看完，不摆搜索和筛选。 */
const FEW = 5

/** 列表会放进弹窗的表单里：在搜索框、日期框里按回车不能把那张表单提交掉。 */
const keepForm = (event: KeyboardEvent) => { if (event.key === 'Enter') event.preventDefault() }

const Icon = ({ d }: { d: string }) => <svg viewBox="0 0 24 24" aria-hidden="true"><path d={d} /></svg>

function Pick({ filter }: { filter: ListFilter }) {
  const picked = filter.options.find(option => option.value === filter.value)
  return (
    <div className={cx('ds-field', 'ds-listbar__pick', filter.value !== '' && 'is-on')}>
      <div className="ds-select">
        <select className="ds-control ds-select__control" aria-label={filter.label} title={picked?.label ?? filter.all} value={picked ? filter.value : ''} onChange={event => filter.set(event.target.value)}>
          <option value="">{filter.all}</option>
          {filter.options.map(option => <option key={option.value} value={option.value} disabled={option.count === 0 && option.value !== filter.value}>{option.count == null ? option.label : `${option.label}（${option.count}）`}</option>)}
        </select>
      </div>
    </div>
  )
}

const CUSTOM = 'custom'
function When({ filter, open, setOpen }: { filter: ListFilter; open: boolean; setOpen: (open: boolean) => void }) {
  const custom = open || filter.value.includes('~')
  const [from = '', to = ''] = filter.value.includes('~') ? filter.value.split('~') : []
  const setDay = (start: string, end: string) => filter.set(start || end ? `${start}~${end}` : '')
  return <>
    <div className={cx('ds-field', 'ds-listbar__pick', filter.value !== '' && 'is-on')}>
      <div className="ds-select">
        <select className="ds-control ds-select__control" aria-label={filter.label} value={custom ? CUSTOM : filter.value} onChange={event => { const next = event.target.value; setOpen(next === CUSTOM); filter.set(next === CUSTOM ? '' : next) }}>
          <option value="">{filter.all}</option>
          {filter.options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
          <option value={CUSTOM}>自选日期</option>
        </select>
      </div>
    </div>
    {custom && (
      <div className="ds-field ds-listbar__days">
        <input type="date" className="ds-control" aria-label={`${filter.label}从`} value={from} max={to || undefined} onKeyDown={keepForm} onChange={event => setDay(event.target.value, to)} />
        <span aria-hidden="true">–</span>
        <input type="date" className="ds-control" aria-label={`${filter.label}到`} value={to} min={from || undefined} onKeyDown={keepForm} onChange={event => setDay(from, event.target.value)} />
      </div>
    )}
  </>
}

function Order({ list }: { list: ListModel }) {
  const { sort, sorts, natural } = list
  const down = sort?.dir === 'desc'
  return (
    <div className="ds-listbar__order">
      <div className="ds-field ds-listbar__pick">
        <div className="ds-select">
          <select className="ds-control ds-select__control" aria-label="排序" value={sort?.key ?? ''} onChange={event => { const next = sorts.find(item => item.key === event.target.value); list.setSort(next ? { key: next.key, dir: next.first } : null) }}>
            {(natural || !sort) && <option value="">{natural ?? '默认顺序'}</option>}
            {sorts.map(item => <option key={item.key} value={item.key}>{`按${item.label}`}</option>)}
          </select>
        </div>
      </div>
      {sort && <button type="button" className="ds-listbar__dir" aria-label={down ? '现在从大到小，点一下反过来' : '现在从小到大，点一下反过来'} title={down ? '从大到小' : '从小到大'} onClick={() => list.setSort({ key: sort.key, dir: down ? 'asc' : 'desc' })}><Icon d={down ? 'M12 5v14m0 0-5-5m5 5 5-5' : 'M12 19V5m0 0-5 5m5-5 5 5'} /></button>}
    </div>
  )
}

export interface ListBarProps {
  list: ListModel
  /** 列表名称，给读屏起名，例如“设备”。 */
  label: string
  /** 搜索框里的提示，写清能找什么，例如“塘名、设备编号”；不传就没有搜索框。 */
  search?: string
  /** 量词：条 / 台 / 张 / 人。 */
  unit?: string
  /** 卡片列表没有表头可点，放一个排序下拉。 */
  sortable?: boolean
  /** 行很少时也一直摆着。 */
  always?: boolean
  /** 页面自己的条件，排在筛选后面。 */
  children?: ReactNode
  /** 靠右的操作，例如“新增”“导出”；行很少时也在。 */
  end?: ReactNode
  className?: string
}

/** 列表上面的一行工具：搜索、筛选、排序，以及“筛出多少 / 一共多少”和清空。 */
export function ListBar({ list, label, search, unit = '条', sortable = false, always = false, children, end, className }: ListBarProps) {
  const [days, setDays] = useState<Record<string, boolean>>({})
  // 手机上下拉多于两个时先收着，列表不被挤下去；点“筛选”再展开。宽屏一直摊开，这个按钮只在窄屏出现（见 components.css）
  const [open, setOpen] = useState(false)
  const picks = list.filters.filter(filter => filter.kind !== 'chips' && !filter.idle && (filter.kind === 'time' || filter.options.length > 0))
  const fold = picks.length + Number(sortable && list.sorts.length > 0) > 2, on = picks.filter(filter => filter.value !== '').length
  const quiet = !always && !list.active && !Object.values(days).some(Boolean) && list.all != null && list.all <= FEW
  if (quiet && !end) return null
  const clear = () => { setDays({}); list.clear() }
  return (
    <div className={cx('ds-listbar', fold && 'ds-listbar--fold', open && 'is-open', className)} role="group" aria-label={`${label}筛选`}>
      {!quiet && <>
        {search && (
          <div className="ds-field ds-listbar__find">
            <Icon d="M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14Zm5 12 4.5 4.5" />
            <input type="search" className="ds-control" aria-label={`搜索${label}`} placeholder={search} value={list.query} onKeyDown={keepForm} onChange={event => list.setQuery(event.target.value)} />
          </div>
        )}
        {fold && <button type="button" className={cx('ds-listbar__more', on > 0 && 'is-on')} aria-expanded={open} onClick={() => setOpen(!open)}><Icon d="M4 7h16M7 12h10M10 17h4" />筛选{on > 0 && <b>{on}</b>}</button>}
        {list.filters.map(filter => filter.idle ? null : filter.kind === 'time'
          ? <When key={filter.key} filter={filter} open={Boolean(days[filter.key])} setOpen={open => setDays(now => ({ ...now, [filter.key]: open }))} />
          : filter.kind === 'chips'
            ? <Segmented key={filter.key} label={filter.label} value={filter.value} onChange={filter.set} options={[{ value: '', label: filter.all, count: filter.count }, ...filter.options]} />
            : filter.options.length > 0 && <Pick key={filter.key} filter={filter} />)}
        {children}
        {sortable && list.sorts.length > 0 && <Order list={list} />}
        {list.active && (
          <p className="ds-listbar__sum" role="status">
            {list.total != null && <span><b>{list.total.toLocaleString('en-US')}</b>{list.all != null && ` / ${list.all.toLocaleString('en-US')}`}{` ${unit}`}</span>}
            <button type="button" onClick={clear}>清空筛选</button>
          </p>
        )}
      </>}
      {end && <div className="ds-listbar__end">{end}</div>}
    </div>
  )
}

export interface ListPagerProps { list: ListModel; label: string; unit?: string; className?: string }
/** 翻页条，条数、页码都从 list 里来。 */
export function ListPager({ list, label, unit, className }: ListPagerProps) {
  return <Pagination label={label} unit={unit} className={className} page={list.page} pageSize={list.size} sizes={list.sizes} total={list.total} hasMore={list.hasMore} count={list.count} busy={list.busy} onPage={list.setPage} onPageSize={list.setSize} />
}

export interface ListFrameProps extends Omit<ListBarProps, 'children' | 'className'> {
  /** 页面自己的筛选条件。 */
  tools?: ReactNode
  /** 本来就一条都没有时写什么；不传就照样画 children（表格会自己写“暂无数据”）。 */
  empty?: ReactNode
  /** 表格或卡片，画 list.rows。 */
  children: ReactNode
  className?: string
}

/**
 * 长列表的外框：工具条 + 内容 + 吸底翻页条。
 * 读取中、没读出来、筛选后一条都没有，这三种样子在这里统一写；页面只管画行，和“本来就没有”时说什么。
 */
export function ListFrame({ list, label, unit, tools, empty, children, className, ...bar }: ListFrameProps) {
  let body = children
  if (list.failed) body = <div className="ds-list__none"><ErrorState compact title="没有读出来" message={list.failed} onRetry={list.retry} /></div>
  else if (list.state === 'loading') body = <div className="ds-list__none"><Loading compact label={`正在读取${label}…`} /></div>
  else if (list.state === 'empty' && list.active) body = <div className="ds-list__none"><EmptyState compact title={`没有符合条件的${label}`} action={<Button size="sm" onClick={list.clear}>清空筛选</Button>} /></div>
  else if (list.state === 'empty' && empty != null) body = <div className="ds-list__none">{typeof empty === 'string' ? <EmptyState compact title={empty} /> : empty}</div>
  return (
    <div className={cx('ds-list', list.busy && 'is-busy', className)} ref={list.anchor} aria-busy={list.busy || undefined}>
      <ListBar list={list} label={label} unit={unit} {...bar}>{tools}</ListBar>
      <div className="ds-list__body">{body}</div>
      {!list.failed && <ListPager list={list} label={label} unit={unit} />}
    </div>
  )
}
