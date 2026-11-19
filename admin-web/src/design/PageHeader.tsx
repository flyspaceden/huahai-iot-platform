import type { ReactNode } from 'react'
import { cx } from './cx'
import { Truncate } from './Truncate'

export interface PageHeaderProps {
  title: string
  description?: ReactNode
  /** 右侧操作；宽度不够时整体换到标题下方。 */
  actions?: ReactNode
  /** 标题上方的小字（如所属模块）。 */
  eyebrow?: string
  className?: string
}

/** 页面标题区：标题可换行（不撑破），说明可换行，操作区自动换行。 */
export function PageHeader({ title, description, actions, eyebrow, className }: PageHeaderProps) {
  return (
    <header className={cx('ds-page-header', className)}>
      <div className="ds-page-header__titles">
        {eyebrow && <p className="ds-page-header__eyebrow"><Truncate text={eyebrow} /></p>}
        <h1 className="ds-page-header__title">{title}</h1>
        {description != null && description !== false && <p className="ds-page-header__desc">{description}</p>}
      </div>
      {actions != null && actions !== false && <div className="ds-page-header__actions">{actions}</div>}
    </header>
  )
}
