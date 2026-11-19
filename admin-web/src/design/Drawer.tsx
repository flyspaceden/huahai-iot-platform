import type { ReactNode, RefObject } from 'react'
import { OverlayFrame } from './overlay'

export interface DrawerProps {
  open: boolean
  onClose: () => void
  title: string
  description?: ReactNode
  /** 底部操作区（右对齐，放不下换行）。 */
  footer?: ReactNode
  /** sm 420 / md 560（默认）/ lg 760；手机上总是全宽。 */
  size?: 'sm' | 'md' | 'lg'
  /** 点遮罩是否关闭，默认是。 */
  closeOnScrim?: boolean
  closeLabel?: string
  /** 打开后优先聚焦的元素；默认聚焦面板内第一个可操作元素。 */
  initialFocus?: RefObject<HTMLElement | null>
  /** 为 true 时关闭按钮禁用，Esc 与点遮罩都不关闭。 */
  closeDisabled?: boolean
  /** 默认渲染到 body；false 为就地渲染（见 OverlayFrame.portal）。 */
  portal?: boolean
  /** 面板额外的 class。 */
  panelClassName?: string
  children?: ReactNode
}

/** 右侧抽屉：role=dialog + aria-modal；Esc 关闭，焦点限制在抽屉内，关闭后回到原处。 */
export function Drawer({ open, onClose, title, description, footer, size = 'md', closeOnScrim = true, closeLabel = '关闭', initialFocus, closeDisabled, portal, panelClassName, children }: DrawerProps) {
  if (!open) return null
  return (
    <OverlayFrame kind="drawer" role="dialog" title={title} description={description} footer={footer} onClose={onClose} closeOnScrim={closeOnScrim} closeLabel={closeLabel} sizeClass={size === 'md' ? undefined : `ds-drawer--${size}`} initialFocus={initialFocus} closeDisabled={closeDisabled} portal={portal} panelClassName={panelClassName}>
      {children}
    </OverlayFrame>
  )
}
