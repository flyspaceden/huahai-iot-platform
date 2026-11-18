import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { IconButton } from './Button'
import type { Tone } from './cx'

export interface ToastOptions {
  message: ReactNode
  tone?: Tone
  /** 自动消失的毫秒数；0 表示不自动消失。默认 4000，严重级 8000。 */
  duration?: number
}

interface ToastItem {
  id: number
  message: ReactNode
  tone: Tone
}

export interface ToastApi {
  /** 显示一条提示，返回编号（可用于 dismiss）。 */
  show: (options: ToastOptions) => number
  dismiss: (id: number) => void
}

const ToastContext = createContext<ToastApi | null>(null)

/** 轻提示容器：放在应用根部。普通提示用 role=status，严重级用 role=alert。 */
export function ToastProvider({ children, max = 4 }: { children: ReactNode; max?: number }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const timers = useRef(new Map<number, number>())
  const nextId = useRef(1)

  const dismiss = useCallback((id: number) => {
    const timer = timers.current.get(id)
    if (timer != null) window.clearTimeout(timer)
    timers.current.delete(id)
    setItems(current => current.filter(item => item.id !== id))
  }, [])

  const show = useCallback(({ message, tone = 'info', duration }: ToastOptions) => {
    const id = nextId.current
    nextId.current += 1
    setItems(current => [...current, { id, message, tone }].slice(-max))
    const life = duration ?? (tone === 'crit' ? 8000 : 4000)
    if (life > 0) timers.current.set(id, window.setTimeout(() => dismiss(id), life))
    return id
  }, [dismiss, max])

  useEffect(() => {
    const pending = timers.current
    return () => { pending.forEach(timer => window.clearTimeout(timer)); pending.clear() }
  }, [])

  const api = useMemo(() => ({ show, dismiss }), [show, dismiss])
  const render = (item: ToastItem) => (
    <div key={item.id} className="ds-toast" data-tone={item.tone}>
      <p className="ds-toast__msg">{item.message}</p>
      <IconButton size="sm" label="关闭提示" icon="×" onClick={() => dismiss(item.id)} />
    </div>
  )
  return (
    <ToastContext.Provider value={api}>
      {children}
      {createPortal(
        <div className="admin-app ds-toast-region">
          <div role="status" aria-live="polite">{items.filter(item => item.tone !== 'crit').map(render)}</div>
          <div role="alert" aria-live="assertive">{items.filter(item => item.tone === 'crit').map(render)}</div>
        </div>,
        document.body,
      )}
    </ToastContext.Provider>
  )
}

/** 在组件内显示轻提示：`const toast = useToast(); toast.show({ message: '已保存', tone: 'ok' })`。 */
export function useToast(): ToastApi {
  const api = useContext(ToastContext)
  if (!api) throw new Error('useToast 需要放在 <ToastProvider> 内使用')
  return api
}
