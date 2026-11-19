import type { ReactNode, RefObject } from 'react'
import { OverlayFrame } from './overlay'

export interface DialogProps {
  open: boolean
  onClose: () => void
  title: string
  description?: ReactNode
  footer?: ReactNode
  /** sm 480（默认）/ md 640。 */
  size?: 'sm' | 'md'
  /** alertdialog：需要用户明确确认的危险操作；此时默认点遮罩不关闭。 */
  role?: 'dialog' | 'alertdialog'
  closeOnScrim?: boolean
  closeLabel?: string
  initialFocus?: RefObject<HTMLElement | null>
  /** 为 true 时关闭按钮禁用，Esc 与点遮罩都不关闭。 */
  closeDisabled?: boolean
  children?: ReactNode
}

/** 居中对话框：role=dialog/alertdialog + aria-modal；Esc 关闭，焦点限制在框内，关闭后回到原处。 */
export function Dialog({ open, onClose, title, description, footer, size = 'sm', role = 'dialog', closeOnScrim, closeLabel = '关闭', initialFocus, closeDisabled, children }: DialogProps) {
  if (!open) return null
  return (
    <OverlayFrame kind="dialog" role={role} title={title} description={description} footer={footer} onClose={onClose} closeOnScrim={closeOnScrim ?? role === 'dialog'} closeLabel={closeLabel} sizeClass={size === 'md' ? 'ds-dialog--md' : undefined} initialFocus={initialFocus} closeDisabled={closeDisabled}>
      {children}
    </OverlayFrame>
  )
}
