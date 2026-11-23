// 完成卡片：对勾 + 结果 + 下一步按钮。开通公司、添加超级管理员共用。
import { useEffect, useRef, type ReactNode } from 'react'

export interface DoneCardProps {
  /** 结果，例如“海丰水产 已开通”。 */
  title: string
  /** 结果下方的一两行事实（姓名、手机号）。 */
  children?: ReactNode
  /** 下一步按钮；第一个按钮会获得焦点。 */
  actions: ReactNode
}

export default function DoneCard({ title, children, actions }: DoneCardProps) {
  const actionsRef = useRef<HTMLDivElement>(null)
  useEffect(() => { actionsRef.current?.querySelector<HTMLButtonElement>('button')?.focus() }, [])
  return <section className="done-card" role="status" aria-label={title}>
    <span className="done-card__mark" aria-hidden="true">
      <svg viewBox="0 0 24 24"><path d="M5 12.5l4.5 4.5L19 7.5" /></svg>
    </span>
    <h3 className="done-card__title">{title}</h3>
    {children != null && <div className="done-card__facts">{children}</div>}
    <div className="done-card__actions" ref={actionsRef}>{actions}</div>
  </section>
}

/** 卡片里的一行事实：标签 + 内容。 */
export function DoneFact({ label, children }: { label: string; children: ReactNode }) {
  return <p className="done-card__fact"><span className="done-card__label">{label}</span><span className="done-card__value">{children}</span></p>
}
