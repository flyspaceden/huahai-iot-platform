import { useEffect } from 'react'
import type { ReactNode } from 'react'
import './asset-workspace.css'
import { Drawer } from './design'

/**
 * 多页共用的编辑/详情弹窗：外框是设计底子的右侧抽屉（Drawer lg，Esc 关闭、焦点限制与归还、点遮罩不关闭）。
 * 就地渲染（portal=false）：里面的旧内容样式依赖页面外壳（.app-shell main …）与 .asset-editor 作用域，迁移期间不丢。
 * 结果未确认 / 提交中（closeDisabled）时禁止关闭，并在离开页面前提示。
 */
export function AssetDialog({ title, onClose, children, closeDisabled = false }: { title: string; onClose: () => void; children: ReactNode; closeDisabled?: boolean }) {
  useEffect(() => { if (!closeDisabled) return; const preventLoss = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }; window.addEventListener('beforeunload', preventLoss); return () => window.removeEventListener('beforeunload', preventLoss) }, [closeDisabled])
  return <Drawer open size="lg" title={title} onClose={onClose} closeLabel="关闭编辑" closeOnScrim={false} closeDisabled={closeDisabled} portal={false} panelClassName="asset-editor">{children}</Drawer>
}
