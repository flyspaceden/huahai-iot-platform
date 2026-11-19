import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useRef } from 'react'
import { ScreenDisplayControls, useScreenDisplay, useShellAppearance } from './ScreenDisplayControls'

function Harness() {
  const controls = useScreenDisplay()
  return <main className={`appearance-${controls.appearance}`}><ScreenDisplayControls
    fullscreen={controls.fullscreen}
    appearance={controls.appearance}
    error={controls.error}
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

it.each([false, true])('全屏切换被浏览器拒绝时给出中文反馈，重试成功后清除：%s', async initiallyFullscreen => {
  let active = initiallyFullscreen
  Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => active ? document.documentElement : null })
  const perform = vi.fn().mockRejectedValueOnce(new Error('TEST_ONLY_BROWSER_REJECTION')).mockImplementationOnce(() => {
    active = !active
    document.dispatchEvent(new Event('fullscreenchange'))
    return Promise.resolve()
  })
  Object.defineProperty(document.documentElement, 'requestFullscreen', { configurable: true, value: perform })
  Object.defineProperty(document, 'exitFullscreen', { configurable: true, value: perform })
  render(<Harness />)
  const action = initiallyFullscreen ? '退出全屏' : '进入全屏'
  fireEvent.click(screen.getByRole('button', { name: action }))
  expect(await screen.findByRole('alert')).toHaveTextContent('全屏切换失败，请重试')
  expect(screen.getByRole('button', { name: action })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: action }))
  await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  expect(screen.getByRole('button', { name: initiallyFullscreen ? '进入全屏' : '退出全屏' })).toBeInTheDocument()
  expect(perform).toHaveBeenCalledTimes(2)
})

it('浏览器不提供全屏接口时清楚提示，不冒成功', async () => {
  Object.defineProperty(document, 'fullscreenElement', { configurable: true, value: null })
  Object.defineProperty(document.documentElement, 'requestFullscreen', { configurable: true, value: undefined })
  render(<Harness />)
  fireEvent.click(screen.getByRole('button', { name: '进入全屏' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('当前浏览器不支持全屏')
  expect(screen.queryByRole('button', { name: '退出全屏' })).not.toBeInTheDocument()
})

function ShellHarness({ appearance }: { appearance: 'light' | 'dark' }) {
  const ref = useRef<HTMLElement>(null)
  useShellAppearance(ref, appearance)
  return <main ref={ref}>大屏</main>
}

it('持有模式的组件把亮 / 暗写到外层大屏外壳，切换时更新，卸载后移除', () => {
  const view = render(<div className="screens-shell" data-testid="shell"><ShellHarness appearance="dark" /></div>)
  expect(screen.getByTestId('shell')).toHaveAttribute('data-appearance', 'dark')
  view.rerender(<div className="screens-shell" data-testid="shell"><ShellHarness appearance="light" /></div>)
  expect(screen.getByTestId('shell')).toHaveAttribute('data-appearance', 'light')
  view.rerender(<div className="screens-shell" data-testid="shell" />)
  expect(screen.getByTestId('shell')).not.toHaveAttribute('data-appearance')
})
