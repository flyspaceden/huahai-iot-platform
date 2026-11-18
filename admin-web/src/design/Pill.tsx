import type { ReactNode } from 'react'
import { cx, plainText, type Tone } from './cx'

export interface PillProps {
  tone?: Tone
  children: ReactNode
  /** 是否显示前面的小圆点，默认显示。 */
  dot?: boolean
  /** 悬停全文；子节点为纯文字时自动生成。 */
  title?: string
  className?: string
}

/** 状态标签（圆点 + 文字）：不换行，过长省略并有 title。 */
export function Pill({ tone = 'neutral', children, dot = true, title, className }: PillProps) {
  return (
    <span className={cx('ds-pill', `ds-pill--${tone}`, dot && 'ds-pill--dot', className)} title={title ?? plainText(children)}>
      <span className="ds-pill__text">{children}</span>
    </span>
  )
}
