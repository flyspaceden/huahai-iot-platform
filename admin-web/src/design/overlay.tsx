import { useEffect, useId, useRef, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { IconButton } from './Button'
import { cx } from './cx'
import { Truncate } from './Truncate'

const FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex]:not([tabindex="-1"])'

/** 面板内可聚焦的元素（弹层、手机导航抽屉的 Tab 循环共用）。 */
export function focusables(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(node => !node.hasAttribute('inert') && node.getAttribute('aria-hidden') !== 'true')
}

let scrollLocks = 0
let savedOverflow = ''
/** 已打开的弹层（后开的在后面）：焦点不在任何弹层里时（例如点了遮罩），Esc 交给最上层处理。 */
const openLayers: symbol[] = []

/**
 * 关闭后焦点回到哪里：打开前的元素还在页面上就回到它；已经不在了（例如那一行认领后从列表消失），
 * 回到主内容区 #main（外壳上带 tabIndex=-1），避免焦点落到 body、读屏从页首重读。
 */
function restoreFocus(previous: HTMLElement | null) {
  if (previous && previous.isConnected && !previous.closest('[inert]')) {
    previous.focus()
    if (document.activeElement === previous) return
  }
  const fallback = document.getElementById('main') ?? document.querySelector<HTMLElement>('main')
  if (!fallback) return
  if (!fallback.hasAttribute('tabindex')) fallback.setAttribute('tabindex', '-1')
  fallback.focus()
}

/**
 * 弹层公共行为：打开时记住原焦点并把焦点移入面板；Tab 在面板内循环；
 * Esc 关闭；关闭后焦点回到打开前的元素；打开期间锁定页面滚动。
 */
function useOverlayFocus(panel: RefObject<HTMLDivElement | null>, initialFocus?: RefObject<HTMLElement | null>) {
  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null
    const root = panel.current
    const target = initialFocus?.current ?? (root ? focusables(root).find(node => !node.classList.contains('ds-overlay__close')) : undefined) ?? root
    target?.focus()
    if (scrollLocks === 0) {
      savedOverflow = document.body.style.overflow
      document.body.style.overflow = 'hidden'
    }
    scrollLocks += 1
    return () => {
      scrollLocks -= 1
      if (scrollLocks === 0) document.body.style.overflow = savedOverflow
      // 还有别的弹层开着时，焦点由它自己管理；只在最后一层关闭时处理“原元素已消失”的兜底
      if (openLayers.length === 0) restoreFocus(previous)
      else if (previous && previous.isConnected) previous.focus()
    }
  }, [panel, initialFocus])
}

/** 焦点不在弹层里时（点了遮罩、页面其他地方被点过）Esc 仍能关闭最上层弹层。 */
function useEscapeFallback(onEscape: () => void) {
  const handler = useRef(onEscape)
  handler.current = onEscape
  useEffect(() => {
    const token = Symbol('overlay')
    openLayers.push(token)
    const onKey = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented || openLayers[openLayers.length - 1] !== token) return
      if (event.target instanceof Element && event.target.closest('.ds-layer')) return // 弹层内的按键由弹层自己处理
      event.preventDefault()
      handler.current()
    }
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('keydown', onKey)
      const index = openLayers.indexOf(token)
      if (index >= 0) openLayers.splice(index, 1)
    }
  }, [])
}

export interface OverlayFrameProps {
  kind: 'drawer' | 'dialog'
  title: string
  description?: ReactNode
  footer?: ReactNode
  children?: ReactNode
  onClose: () => void
  closeOnScrim: boolean
  closeLabel: string
  role: 'dialog' | 'alertdialog'
  sizeClass?: string
  initialFocus?: RefObject<HTMLElement | null>
  /** 为 true 时关闭按钮禁用，Esc 与点遮罩都不关闭（例如提交中、结果未确认）。 */
  closeDisabled?: boolean
  /**
   * 默认 true：渲染到 body。false：就地渲染（仍是 fixed 全屏层），用于内容还依赖页面外壳样式
   * （.app-shell main …）的旧弹窗内容，迁移期间外框换成设计底子、内容样式不丢。
   */
  portal?: boolean
  /** 面板额外的 class（给旧内容样式保留作用域，例如 asset-editor）。 */
  panelClassName?: string
}

/** Drawer 与 Dialog 共用的结构：遮罩 + 面板（标题、说明、关闭按钮、内容、底部操作）。渲染到 body。 */
export function OverlayFrame({ kind, title, description, footer, children, onClose, closeOnScrim, closeLabel, role, sizeClass, initialFocus, closeDisabled = false, portal = true, panelClassName }: OverlayFrameProps) {
  const panel = useRef<HTMLDivElement>(null)
  const auto = useId().replace(/:/g, '')
  const titleId = `ds-${auto}-title`
  const descId = `ds-${auto}-desc`
  useEscapeFallback(() => { if (!closeDisabled) onClose() })
  useOverlayFocus(panel, initialFocus)

  const onKeyDown = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === 'Escape') {
      event.stopPropagation()
      event.preventDefault()
      if (!closeDisabled) onClose()
      return
    }
    if (event.key !== 'Tab' || !panel.current) return
    const items = focusables(panel.current)
    if (items.length === 0) {
      event.preventDefault()
      panel.current.focus()
      return
    }
    const first = items[0]
    const last = items[items.length - 1]
    if (event.shiftKey && (document.activeElement === first || document.activeElement === panel.current)) {
      event.preventDefault()
      last.focus()
    } else if (!event.shiftKey && document.activeElement === last) {
      event.preventDefault()
      first.focus()
    }
  }

  const hasDescription = description != null && description !== false
  const layer = (
    // 阻止点击沿 React 树冒泡到打开它的组件（例如表格行的整行点击）
    <div className={cx('admin-app', 'ds-layer', kind === 'dialog' && 'ds-layer--center')} onKeyDown={onKeyDown} onClick={event => event.stopPropagation()}>
      {/* 按下遮罩不抢走焦点：不能点遮罩关闭时，焦点仍留在面板里，Tab 循环与 Esc 照常 */}
      <div className="ds-scrim" aria-hidden="true" onMouseDown={event => event.preventDefault()} onClick={closeOnScrim && !closeDisabled ? onClose : undefined} />
      <div
        ref={panel}
        className={cx(kind === 'drawer' ? 'ds-drawer' : 'ds-dialog', sizeClass, panelClassName)}
        role={role}
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={hasDescription ? descId : undefined}
        tabIndex={-1}
      >
        <header className="ds-overlay__head">
          <div className="ds-overlay__titles">
            <h2 className="ds-overlay__title" id={titleId}><Truncate text={title} lines={2} /></h2>
            {hasDescription && <p className="ds-overlay__desc" id={descId}>{description}</p>}
          </div>
          <IconButton className="ds-overlay__close" label={closeLabel} icon="×" disabled={closeDisabled} onClick={onClose} />
        </header>
        {children != null && children !== false && <div className="ds-overlay__body">{children}</div>}
        {footer != null && footer !== false && <footer className="ds-overlay__foot">{footer}</footer>}
      </div>
    </div>
  )
  return portal ? createPortal(layer, document.body) : layer
}
