import { useEffect, useState } from 'react'

type Appearance = 'dark' | 'light'
const storageKey = 'huahai-screen-appearance'

function savedAppearance(): Appearance {
  try { return window.localStorage.getItem(storageKey) === 'light' ? 'light' : 'dark' }
  catch { return 'dark' }
}

export function useScreenDisplay() {
  const [appearance, setAppearance] = useState<Appearance>(savedAppearance)
  const [fullscreen, setFullscreen] = useState(() => Boolean(document.fullscreenElement))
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
    if (document.fullscreenElement) await document.exitFullscreen?.()
    else await document.documentElement.requestFullscreen?.()
  }
  return { appearance, fullscreen, toggleAppearance, toggleFullscreen }
}

export function ScreenDisplayControls({ fullscreen, appearance, onFullscreen, onAppearance }: {
  fullscreen: boolean
  appearance: Appearance
  onFullscreen: () => void
  onAppearance: () => void
}) {
  return <div className="screen-display-controls">
    <button type="button" onClick={onAppearance} aria-label={appearance === 'dark' ? '切换到亮色' : '切换到暗色'}>{appearance === 'dark' ? '亮色模式' : '暗色模式'}</button>
    <button type="button" onClick={onFullscreen}>{fullscreen ? '退出全屏' : '进入全屏'}</button>
  </div>
}
