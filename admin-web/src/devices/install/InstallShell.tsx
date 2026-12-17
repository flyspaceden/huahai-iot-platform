// 加盒子、加探头共用的：外框（标题、步骤条、装在哪）和一步步的进度。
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

export const InstallIcon = ({ path, size = 40 }: { path: string; size?: number }) => <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={path} /></svg>

/** 进度：done 之前的都做完了，第 done 个正在做。 */
export function Ticks({ steps, done, idle = false }: { steps: readonly string[]; done: number; /** 停下来了，不转圈 */ idle?: boolean }) {
  return <ol className="add-box-ticks">{steps.map((text, index) => {
    const state = index < done ? 'done' : index === done && !idle ? 'current' : 'todo'
    return <li key={text} data-state={state} aria-current={state === 'current' ? 'step' : undefined}>
      {state === 'done' ? <InstallIcon path="m5 12 5 5 9-10" size={20} /> : state === 'current' ? <span className="ds-spinner" aria-hidden="true" /> : <span className="add-box-dot" aria-hidden="true" />}{text}
    </li>
  })}</ol>
}
