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

interface ToastTimer {
  /** 正在计时的 setTimeout；暂停时为 null。 */
  timer: number | null
  /** 计时结束的时间点（计时中有效）。 */
  deadline: number
  /** 还剩多少毫秒（暂停时有效）。 */
  remaining: number
}

/**
 * 轻提示容器：放在应用根部。普通提示用 role=status，严重级用 role=alert。
 * 鼠标悬停或键盘焦点在提示上时暂停自动消失，移开后按剩余时间继续。
 * 超过 max 条时先挤掉最早的普通提示，严重提示只在全部都是严重时才被挤掉。
 */
export function ToastProvider({ children, max = 4 }: { children: ReactNode; max?: number }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const timers = useRef(new Map<number, ToastTimer>())
  const nextId = useRef(1)

  const clearTimer = useCallback((id: number) => {
    const entry = timers.current.get(id)
    if (entry?.timer != null) window.clearTimeout(entry.timer)
    timers.current.delete(id)
  }, [])

  const dismiss = useCallback((id: number) => {
    clearTimer(id)
    setItems(current => current.filter(item => item.id !== id))
  }, [clearTimer])

  const start = useCallback((id: number, life: number) => {
    timers.current.set(id, { timer: window.setTimeout(() => dismiss(id), life), deadline: Date.now() + life, remaining: life })
  }, [dismiss])

  const show = useCallback(({ message, tone = 'info', duration }: ToastOptions) => {
    const id = nextId.current
    nextId.current += 1
    setItems(current => {
      const next = [...current, { id, message, tone }]
      while (next.length > max) {
        const victim = next.findIndex(item => item.tone !== 'crit')
        const [dropped] = next.splice(victim >= 0 ? victim : 0, 1)
        clearTimer(dropped.id)
      }
      return next
    })
    const life = duration ?? (tone === 'crit' ? 8000 : 4000)
    if (life > 0) start(id, life)
    return id
  }, [clearTimer, max, start])

  const pause = useCallback((id: number) => {
    const entry = timers.current.get(id)
    if (!entry || entry.timer == null) return
    window.clearTimeout(entry.timer)
    timers.current.set(id, { timer: null, deadline: entry.deadline, remaining: Math.max(0, entry.deadline - Date.now()) })
  }, [])

  const resume = useCallback((id: number) => {
    const entry = timers.current.get(id)
    if (!entry || entry.timer != null) return
    // 至少再留 1 秒，免得移开鼠标的瞬间就消失
    start(id, Math.max(entry.remaining, 1000))
  }, [start])

  useEffect(() => {
    const pending = timers.current
    return () => { pending.forEach(entry => { if (entry.timer != null) window.clearTimeout(entry.timer) }); pending.clear() }
  }, [])

  const api = useMemo(() => ({ show, dismiss }), [show, dismiss])
  const render = (item: ToastItem) => (
    <div key={item.id} className="ds-toast" data-tone={item.tone}
      onMouseEnter={() => pause(item.id)} onMouseLeave={() => resume(item.id)}
      onFocus={() => pause(item.id)}
      onBlur={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null)) resume(item.id) }}>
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
