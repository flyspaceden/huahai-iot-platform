// 已下线功能的旧地址：说明已下线，并给出去塘总览的按钮（养殖记录、投喂、水质都已并入塘总览）。
import { Button, EmptyState, PageHeader } from './design'

export default function RetiredFeature({ name, onPonds, pondsLabel = '前往塘/地块总览' }: { name: string; onPonds: () => void; pondsLabel?: string }) {
  return (
    <section className="page-section" aria-label="该功能已下线">
      <PageHeader title="该功能已下线" description={`“${name}”属于旧版功能，已从后台移除；原有记录仍保留在系统中。`} />
      <EmptyState title={`“${name}”已下线`} description="养殖记录、投喂和水质情况请到塘/地块总览查看与记录。"
        action={<Button variant="primary" onClick={onPonds}>{pondsLabel}</Button>} />
    </section>
  )
}
