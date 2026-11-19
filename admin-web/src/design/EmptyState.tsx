import type { ReactNode } from 'react'
import { Button } from './Button'
import { cx } from './cx'

interface StateBase {
  /** 紧凑版：用于表格内、卡片内。 */
  compact?: boolean
  className?: string
}

export interface EmptyStateProps extends StateBase {
  title: string
  description?: ReactNode
  /** 下一步操作，例如“新增提醒项”按钮。 */
  action?: ReactNode
}

/** 空状态：说明为什么没有内容，以及下一步可以做什么。 */
export function EmptyState({ title, description, action, compact, className }: EmptyStateProps) {
  return (
    <div className={cx('ds-state', 'ds-state--empty', compact && 'ds-state--compact', className)}>
      <p className="ds-state__title">{title}</p>
      {description != null && description !== false && <p className="ds-state__desc">{description}</p>}
      {action != null && action !== false && <div className="ds-state__action">{action}</div>}
    </div>
  )
}

export interface LoadingProps extends StateBase {
  label?: string
}

/** 加载中：role=status，读屏会播报。 */
export function Loading({ label = '正在加载…', compact, className }: LoadingProps) {
  return (
    <div className={cx('ds-state', 'ds-state--loading', compact && 'ds-state--compact', className)} role="status" aria-live="polite">
      <span className="ds-spinner" aria-hidden="true" />
      <span>{label}</span>
    </div>
  )
}

export interface ErrorStateProps extends StateBase {
  title?: string
  message?: ReactNode
  /** 提供后显示“重试”按钮。 */
  onRetry?: () => void
  retryLabel?: string
}

/** 出错：role=alert，说明发生了什么，可重试时给出按钮。 */
export function ErrorState({ title = '加载失败', message, onRetry, retryLabel = '重试', compact, className }: ErrorStateProps) {
  return (
    <div className={cx('ds-state', 'ds-state--error', compact && 'ds-state--compact', className)} role="alert">
      <p className="ds-state__title">{title}</p>
      {message != null && message !== false && <p className="ds-state__desc">{message}</p>}
      {onRetry && <div className="ds-state__action"><Button size="sm" onClick={onRetry}>{retryLabel}</Button></div>}
    </div>
  )
}
