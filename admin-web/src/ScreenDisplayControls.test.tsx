import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { ScreenDisplayControls, useScreenDisplay } from './ScreenDisplayControls'

function Harness() {
  const controls = useScreenDisplay()
  return <main className={`appearance-${controls.appearance}`}><ScreenDisplayControls
    fullscreen={controls.fullscreen}
    appearance={controls.appearance}
    onFullscreen={() => { void controls.toggleFullscreen() }}
    onAppearance={controls.toggleAppearance}
  /></main>
}

afterEach(() => { cleanup(); window.localStorage.clear() })

it('changes the full-screen action with the browser state and persists appearance', () => {
  let active = false
  Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => active ? document.documentElement : null })
  const request = vi.fn(() => { active = true; document.dispatchEvent(new Event('fullscreenchange')); return Promise.resolve() })
  const exit = vi.fn(() => { active = false; document.dispatchEvent(new Event('fullscreenchange')); return Promise.resolve() })
  Object.defineProperty(document.documentElement, 'requestFullscreen', { configurable: true, value: request })
  Object.defineProperty(document, 'exitFullscreen', { configurable: true, value: exit })
  const { unmount } = render(<Harness />)
  expect(screen.getByRole('button', { name: '进入全屏' }).querySelector('svg')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '切换到亮色' }).querySelector('svg')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '进入全屏' }))
  expect(request).toHaveBeenCalledOnce()
  expect(screen.getByRole('button', { name: '退出全屏' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '退出全屏' }))
  expect(exit).toHaveBeenCalledOnce()
  expect(screen.getByRole('button', { name: '进入全屏' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '切换到亮色' }))
  expect(document.querySelector('.appearance-light')).toBeInTheDocument()
  expect(window.localStorage.getItem('huahai-screen-appearance')).toBe('light')
  unmount()
  render(<Harness />)
  expect(screen.getByRole('button', { name: '切换到暗色' })).toBeInTheDocument()
})
