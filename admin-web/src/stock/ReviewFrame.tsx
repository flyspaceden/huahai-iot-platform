// 核对页的外框：左边原图，右边表单，最下面是合计和确认按钮。进货、出库共用。
import { useEffect, useRef, type ReactNode } from 'react'
import { Button } from '../design'
import type { Issue } from './match'
import { moneyText } from './money'
import type { DocDetail, Money } from './stock.api'

/** 把光标带到第一处要人看的地方；stop 时只找不改就不能确认的。 */
function goTo(root: HTMLElement | null, stop = false, after?: Element | null) {
  const marks = [...root?.querySelectorAll<HTMLElement>(stop ? '[data-check="stop"]' : '[data-check]') ?? []]
  const next = after ? marks.find(mark => !mark.contains(after) && after.compareDocumentPosition(mark) & Node.DOCUMENT_POSITION_FOLLOWING) ?? marks[0] : marks[0]
  next?.closest('details')?.setAttribute('open', '')
  const field = next?.querySelector<HTMLElement>('input, select, textarea') ?? next?.querySelector<HTMLElement>('button')
  const at = field ?? next
  at?.focus({ preventScroll: true })
  at?.scrollIntoView?.({ block: 'center' })
}

export function ReviewFrame({ document: doc, viewer, issues, total, complete, submitLabel, busy, uncertain, error, onSubmit, children }: {
  document: DocDetail | null; viewer: ReactNode; issues: Issue[]; total: Money; complete: boolean
  submitLabel: string; busy: boolean; uncertain: boolean; error: string; onSubmit: () => void; children: ReactNode
}) {
  const form = useRef<HTMLFormElement>(null), last = useRef<Element | null>(null)
  // 只在刚打开时带一次，人在填的时候不抢光标
  useEffect(() => goTo(form.current), [])
  const opened = [...doc?.used_by.filter(slip => slip.status === 'ACTIVE') ?? [], ...doc?.duplicates ?? []]
  const submit = () => { if (issues.some(issue => issue.stop)) goTo(form.current, true); else onSubmit() }
  return <div className="stock-review" data-viewer={viewer ? '' : undefined}>
    {viewer}
    <form ref={form} className="stock-form" noValidate onSubmit={event => { event.preventDefault(); if (!busy) submit() }}
      onBlur={event => { last.current = event.target }}
      // 扫码枪和回车不能把整张单交上去，只有点按钮才算
      onKeyDown={event => { if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault() }}>
      {issues.length > 0 && <div className="stock-look" role="status"><span>要看 {issues.length} 处</span><Button size="sm" onClick={() => goTo(form.current, false, last.current)}>下一处</Button></div>}
      <fieldset className="stock-fields" disabled={busy || uncertain}>{children}</fieldset>
      <footer className="stock-foot">
        {opened.length > 0 && <p className="stock-notice" data-tone="warn" role="status">这份单据已经开过 {[...new Set(opened.map(slip => slip.no))].join('、')}</p>}
        {error && <p role="alert" className="stock-error">{error}</p>}
        <span>{complete || total === null ? '合计' : '已填部分合计'} <strong>{moneyText(total)}</strong></span>
        <Button type="submit" variant="primary" loading={busy}>{submitLabel}</Button>
      </footer>
    </form>
  </div>
}
