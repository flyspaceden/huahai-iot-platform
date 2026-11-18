import { useEffect, useLayoutEffect, useState, type RefObject } from 'react'

type Appearance = 'dark' | 'light'
const storageKey = 'huahai-screen-appearance'

function savedAppearance(): Appearance {
  try { return window.localStorage.getItem(storageKey) === 'light' ? 'light' : 'dark' }
  catch { return 'dark' }
}

export function useScreenDisplay() {
  const [appearance, setAppearance] = useState<Appearance>(savedAppearance)
  const [fullscreen, setFullscreen] = useState(() => Boolean(document.fullscreenElement))
  const [error, setError] = useState('')
  useEffect(() => {
    const syncFullscreen = () => setFullscreen(Boolean(document.fullscreenElement))
    const syncAppearance = (event: StorageEvent) => {
      if (event.key === storageKey) setAppearance(savedAppearance())
    }
    document.addEventListener('fullscreenchange', syncFullscreen)
    window.addEventListener('storage', syncAppearance)
    return () => {
      document.removeEventListener('fullscreenchange', syncFullscreen)
      window.removeEventListener('storage', syncAppearance)
    }
  }, [])
  const toggleAppearance = () => {
    const next = appearance === 'dark' ? 'light' : 'dark'
    setAppearance(next)
    try { window.localStorage.setItem(storageKey, next) } catch { /* 私密模式仍可在当前页面切换 */ }
  }
  const toggleFullscreen = async () => {
    setError('')
    const perform = document.fullscreenElement ? document.exitFullscreen?.bind(document) : document.documentElement.requestFullscreen?.bind(document.documentElement)
    if (!perform) { setError('当前浏览器不支持全屏'); return }
    try { await perform() }
    catch { setError('全屏切换失败，请重试') }
  }
  return { appearance, fullscreen, error, toggleAppearance, toggleFullscreen }
}

/**
 * 把当前亮 / 暗模式写到外层 .screens-shell 的 data-appearance 上（大屏令牌按它切换，顶部导航条随之变色）。
 * 由持有模式状态的组件调用；卸载时移除，外壳回到默认亮色（目录、配置页）。
 */
export function useShellAppearance(ref: RefObject<HTMLElement | null>, appearance: Appearance) {
  useLayoutEffect(() => {
    const shell = ref.current?.closest<HTMLElement>('.screens-shell')
    if (!shell) return
    shell.dataset.appearance = appearance
    return () => { if (shell.dataset.appearance === appearance) delete shell.dataset.appearance }
  }, [ref, appearance])
}

export function ScreenDisplayControls({ fullscreen, appearance, error, onFullscreen, onAppearance }: {
  fullscreen: boolean
  appearance: Appearance
  error?: string
  onFullscreen: () => void
  onAppearance: () => void
}) {
  return <div className="screen-display-controls">
    <button type="button" className="screen-icon-button" onClick={onAppearance} aria-label={appearance === 'dark' ? '切换到亮色' : '切换到暗色'} title={appearance === 'dark' ? '切换到亮色' : '切换到暗色'}>
      {appearance === 'dark'
        ? <svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M4.9 4.9l1.4 1.4m11.4 11.4 1.4 1.4M19.1 4.9l-1.4 1.4M6.3 17.7l-1.4 1.4"/></svg>
        : <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.2 15.8A8.8 8.8 0 0 1 8.2 3.8 8.8 8.8 0 1 0 20.2 15.8Z"/></svg>}
    </button>
    <button type="button" className="screen-icon-button" onClick={onFullscreen} aria-label={fullscreen ? '退出全屏' : '进入全屏'} title={fullscreen ? '退出全屏' : '进入全屏'}>
      {fullscreen
        ? <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3v6H3m12-6v6h6M3 15h6v6m12-6h-6v6"/></svg>
        : <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6"/></svg>}
    </button>
    {error && <span role="alert" className="screen-display-error">{error}</span>}
  </div>
}
