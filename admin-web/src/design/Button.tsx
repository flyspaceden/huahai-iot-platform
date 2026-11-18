import type { ComponentPropsWithRef, ReactNode } from 'react'
import { cx, plainText } from './cx'

export type ButtonVariant = 'primary' | 'secondary' | 'text' | 'danger'
export type ButtonSize = 'sm' | 'md'

export interface ButtonProps extends ComponentPropsWithRef<'button'> {
  variant?: ButtonVariant
  size?: ButtonSize
  /** 处理中：按钮禁用、显示转圈、aria-busy=true，防止重复提交。 */
  loading?: boolean
  /** 文字前的图标（装饰用，读屏会忽略）。 */
  icon?: ReactNode
  /** 占满一行。 */
  block?: boolean
}

/** 按钮：文字不换行，放不下时省略并提供 title 全文。默认 type="button"，不会误提交表单。 */
export function Button({ variant = 'secondary', size = 'md', loading = false, icon, block = false, className, children, disabled, type = 'button', title, ...rest }: ButtonProps) {
  const label = plainText(children)
  return (
    <button
      {...rest}
      type={type}
      title={title}
      className={cx('ds-btn', `ds-btn--${variant}`, size === 'sm' && 'ds-btn--sm', block && 'ds-btn--block', className)}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
    >
      {loading ? <span className="ds-spinner" aria-hidden="true" /> : icon != null && <span className="ds-btn__icon" aria-hidden="true">{icon}</span>}
      {children != null && children !== false && <span className="ds-btn__label" title={title ? undefined : label}>{children}</span>}
    </button>
  )
}

export interface IconButtonProps extends Omit<ButtonProps, 'children' | 'icon' | 'block'> {
  /** 读屏与悬停提示用的文字，必填。 */
  label: string
  icon: ReactNode
}

/** 只有图标的按钮：用 label 作为无障碍名称和悬停提示。 */
export function IconButton({ label, icon, variant = 'text', className, loading, ...rest }: IconButtonProps) {
  return (
    <Button {...rest} variant={variant} loading={loading} aria-label={label} title={label} className={cx('ds-btn--icon', className)}>
      {loading ? null : <span className="ds-btn__icon" aria-hidden="true">{icon}</span>}
    </Button>
  )
}
