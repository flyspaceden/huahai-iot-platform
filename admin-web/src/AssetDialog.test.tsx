import { fireEvent, render, screen } from '@testing-library/react'
import { AssetDialog } from './AssetDialog'

it('关闭保护变化后Escape和关闭按钮都使用最新状态，不卸载结果未确认的弹窗', () => {
  const close = vi.fn()
  const view = render(<AssetDialog title="保存保护" onClose={close}><button>当前操作</button></AssetDialog>)
  view.rerender(<AssetDialog title="保存保护" closeDisabled onClose={close}><button>当前操作</button></AssetDialog>)
  fireEvent.keyDown(document, { key: 'Escape' }); fireEvent.click(screen.getByRole('button', { name: '关闭编辑' })); expect(close).not.toHaveBeenCalled()
  const unload = new Event('beforeunload', { cancelable: true }); window.dispatchEvent(unload); expect(unload.defaultPrevented).toBe(true)
  view.rerender(<AssetDialog title="保存保护" onClose={close}><button>当前操作</button></AssetDialog>)
  fireEvent.keyDown(document, { key: 'Escape' }); expect(close).toHaveBeenCalledOnce()
})

describe('AssetDialog（多页共用弹窗）迁到设计底子', () => {
  it('外框是就地渲染的 design 抽屉：带 asset-editor 作用域，关闭按钮名“关闭编辑”，Esc 关闭，点遮罩不关闭', async () => {
    const onClose = vi.fn()
    const { container } = render(<main><AssetDialog title="新建基地" onClose={onClose}><label>名称<input /></label></AssetDialog></main>)
    const dialog = screen.getByRole('dialog', { name: '新建基地' })
    expect(dialog).toHaveClass('ds-drawer', 'ds-drawer--lg', 'asset-editor')
    expect(dialog).toHaveAttribute('aria-modal', 'true')
    // 就地渲染：仍在页面 main 里，旧内容样式（.app-shell main …）继续生效
    expect(container.querySelector('main')).toContainElement(dialog)
    fireEvent.click(document.querySelector('.ds-scrim')!)
    expect(onClose).not.toHaveBeenCalled()
    fireEvent.keyDown(screen.getByLabelText('名称'), { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: '关闭编辑' }))
    expect(onClose).toHaveBeenCalledTimes(2)
  })

  it('结果未确认时禁止关闭，并在离开页面前提示', async () => {
    const onClose = vi.fn()
    render(<AssetDialog title="上传检测资料" closeDisabled onClose={onClose}><input aria-label="备注" /></AssetDialog>)
    expect(screen.getByRole('button', { name: '关闭编辑' })).toBeDisabled()
    fireEvent.keyDown(screen.getByLabelText('备注'), { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })
})
