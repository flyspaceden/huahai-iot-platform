import type { ReactNode } from 'react'
import { cx, plainText, type Tone } from './cx'
import { Truncate } from './Truncate'

export interface CardProps {
  title?: string
  description?: ReactNode
  /** 右上角操作区，放不下时换到标题下方。 */
  actions?: ReactNode
  /** 顶部 3px 色条，用于严重/预警等强调。 */
  tone?: Exclude<Tone, 'neutral'>
  /** 标题层级，默认 h2。 */
  headingLevel?: 2 | 3
  /** 去掉内边距（例如卡片里直接放表格）。 */
  flush?: boolean
  className?: string
  children?: ReactNode
}

/** 卡片：白底细边框；标题过长省略并有 title。 */
export function Card({ title, description, actions, tone, headingLevel = 2, flush, className, children }: CardProps) {
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  const hasHead = title != null || description != null || actions != null
  return (
    <section className={cx('ds-card', flush && 'ds-card--flush', className)} data-tone={tone}>
      {hasHead && (
        <header className="ds-card__head">
          <div className="ds-card__titles">
            {title != null && <Heading className="ds-card__title"><Truncate text={title} /></Heading>}
            {description != null && <p className="ds-card__desc">{description}</p>}
          </div>
          {actions != null && <div className="ds-card__actions">{actions}</div>}
        </header>
      )}
      {children != null && <div className="ds-card__body">{children}</div>}
    </section>
  )
}

export interface KPIProps {
  label: string
  value: ReactNode
  unit?: string
  tone?: Tone
  hint?: ReactNode
  /** lg：40px 大数字，用于页面最重要的一个指标。 */
  size?: 'md' | 'lg'
  className?: string
}

/** 指标块：标签 + 等宽大数字（+ 单位）；数字过长省略并有 title。 */
export function KPI({ label, value, unit, tone, hint, size = 'md', className }: KPIProps) {
  const text = plainText(value)
  return (
    <div className={cx('ds-kpi', size === 'lg' && 'ds-kpi--lg', className)} data-tone={tone} role="group" aria-label={label}>
      <span className="ds-kpi__label"><Truncate text={label} /></span>
      <div className="ds-kpi__value">
        <span className="ds-kpi__num" title={text != null ? `${text}${unit ? ` ${unit}` : ''}` : undefined}>{value}</span>
        {unit && <span className="ds-kpi__unit">{unit}</span>}
      </div>
      {hint != null && hint !== false && <p className="ds-kpi__hint">{hint}</p>}
    </div>
  )
}

/** 指标块网格：自动按宽度排列，每块最窄 180px。 */
export function KPIGrid({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cx('ds-kpi-grid', className)}>{children}</div>
}
