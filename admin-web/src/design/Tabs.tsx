import { useRef, type KeyboardEvent } from 'react'
import { cx } from './cx'
import { Truncate } from './Truncate'

/** 方向键 / Home / End 在一组选项间移动，跳过禁用项。返回新下标，无可用项时返回 -1。 */
function nextEnabledIndex(current: number, key: string, disabled: boolean[]): number {
  const count = disabled.length
  if (count === 0) return -1
  const step = key === 'ArrowLeft' || key === 'ArrowUp' ? -1 : 1
  let index = key === 'Home' ? -1 : key === 'End' ? count : current
  const direction = key === 'Home' ? 1 : key === 'End' ? -1 : step
  for (let tried = 0; tried < count; tried += 1) {
    index = (index + direction + count) % count
    if (!disabled[index]) return index
  }
  return -1
}

const NAV_KEYS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End']

export interface TabItem {
  key: string
  label: string
  /** 标签旁的数量角标。 */
  count?: number
  disabled?: boolean
}

export interface TabsProps {
  items: TabItem[]
  value: string
  onChange: (key: string) => void
  /** 点击当前已选中的标签时调用（默认什么也不做）。 */
  onReselect?: (key: string) => void
  /** 读屏用名称，例如“预警分类”。 */
  label: string
  /** 提供后，每个标签的 aria-controls 指向 `${idPrefix}-panel-${key}`，配合 tabPanelProps 使用。 */
  idPrefix?: string
  className?: string
}

/** 页内标签页：单行，放不下时横向滚动；←/→/Home/End 切换。 */
export function Tabs({ items, value, onChange, onReselect, label, idPrefix, className }: TabsProps) {
  const refs = useRef<Array<HTMLButtonElement | null>>([])
  const activeIndex = items.findIndex(item => item.key === value)
  const focusIndex = activeIndex >= 0 ? activeIndex : Math.max(0, items.findIndex(item => !item.disabled))
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!NAV_KEYS.includes(event.key)) return
    event.preventDefault()
    const next = nextEnabledIndex(focusIndex, event.key, items.map(item => Boolean(item.disabled)))
    if (next < 0) return
    refs.current[next]?.focus()
    if (items[next].key !== value) onChange(items[next].key)
  }
  return (
    <div className={cx('ds-tabs', className)} role="tablist" aria-label={label} onKeyDown={onKeyDown}>
      {items.map((item, index) => {
        const selected = index === activeIndex
        return (
          <button
            key={item.key}
            ref={node => { refs.current[index] = node }}
            type="button"
            role="tab"
            id={idPrefix ? `${idPrefix}-tab-${item.key}` : undefined}
            aria-controls={idPrefix ? `${idPrefix}-panel-${item.key}` : undefined}
            aria-selected={selected}
            tabIndex={index === focusIndex ? 0 : -1}
            disabled={item.disabled}
            className={cx('ds-tab', selected && 'is-active')}
            onClick={() => { if (selected) onReselect?.(item.key); else onChange(item.key) }}
          >
            <Truncate text={item.label} />
            {item.count != null && <span className="ds-tab__count">{item.count}</span>}
          </button>
        )
      })}
    </div>
  )
}

/** 标签页内容区的无障碍属性：`<section {...tabPanelProps('alerts', key)}>`。 */
export function tabPanelProps(idPrefix: string, key: string) {
  return { id: `${idPrefix}-panel-${key}`, role: 'tabpanel' as const, 'aria-labelledby': `${idPrefix}-tab-${key}`, tabIndex: 0 }
}

export interface SegmentedOption {
  value: string
  label: string
  /** 选项旁的数量（等宽数字）。 */
  count?: number
  disabled?: boolean
}

export interface SegmentedProps {
  options: SegmentedOption[]
  value: string
  onChange: (value: string) => void
  /** 读屏用名称，例如“时间范围”。 */
  label: string
  className?: string
}

/** 分段选择（单选）：role=radiogroup，选中项高亮为强调色；←/→ 切换。 */
export function Segmented({ options, value, onChange, label, className }: SegmentedProps) {
  const refs = useRef<Array<HTMLButtonElement | null>>([])
  const activeIndex = options.findIndex(option => option.value === value)
  const focusIndex = activeIndex >= 0 ? activeIndex : Math.max(0, options.findIndex(option => !option.disabled))
  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (!NAV_KEYS.includes(event.key)) return
    event.preventDefault()
    const next = nextEnabledIndex(focusIndex, event.key, options.map(option => Boolean(option.disabled)))
    if (next < 0) return
    refs.current[next]?.focus()
    if (options[next].value !== value) onChange(options[next].value)
  }
  return (
    <div className={cx('ds-segmented', className)} role="radiogroup" aria-label={label} onKeyDown={onKeyDown}>
      {options.map((option, index) => {
        const active = index === activeIndex
        return (
          <button
            key={option.value}
            ref={node => { refs.current[index] = node }}
            type="button"
            role="radio"
            aria-checked={active}
            tabIndex={index === focusIndex ? 0 : -1}
            disabled={option.disabled}
            className={cx('ds-segmented__opt', active && 'is-active')}
            onClick={() => { if (!active) onChange(option.value) }}
          >
            <Truncate text={option.label} />
            {option.count != null && <span className="ds-segmented__count">{option.count}</span>}
          </button>
        )
      })}
    </div>
  )
}
