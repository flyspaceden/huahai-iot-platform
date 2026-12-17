// 加盒子、加探头共用的外框：标题、步骤条、装在哪，下面是这一步的内容。
import type { ReactNode } from 'react'
import { Button } from '../../design'
import './install.css'

export type InstallShellProps = {
  title: string
  /** 装在哪、哪台盒子；要能“换”时把按钮一起放进来。 */
  place: ReactNode
  steps: readonly string[]
  /** 从 0 数；等于步数时全部做完。 */
  current: number
  children: ReactNode
  /** 给了才有“返回”。 */
  onBack?: () => void
}
export function InstallShell({ title, place, steps, current, children, onBack }: InstallShellProps) {
  return <section className="setup">
    {onBack && <Button variant="text" className="setup-back" onClick={onBack}>‹ 返回</Button>}
    <h1>{title}</h1>
    {steps.length > 0 && <ol className="setup-steps" aria-label="步骤">
      {steps.map((step, index) => <li key={step} data-state={index < current ? 'done' : index === current ? 'current' : 'todo'} aria-current={index === current ? 'step' : undefined}>{step}</li>)}
    </ol>}
    <div className="setup-card">
      {place && <div className="setup-place">{place}</div>}
      {children}
    </div>
  </section>
}
