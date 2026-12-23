// 核对页的外框：左边原图，右边表单，最下面是合计和确认按钮。进货、出库共用。
import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Button } from '../design'
import type { LinePages } from './LineEditor'
import type { Issue } from './match'
import { moneyText } from './money'
import type { DocDetail, Money } from './stock.api'

const FIELDS = ['target', 'quantity', 'unit_price', 'serials', 'replaces']
/** 下一处要人看的在哪：表头看页面上的，明细按全部行算（可能在别的页）。stop 时只找不改就不能确认的；after 是刚才在填的地方。 */
function nextPath(root: HTMLElement, issues: Issue[], keys: string[], stop = false, after?: Element | null): string | undefined {
  const heads = [...root.querySelectorAll<HTMLElement>(stop ? '[data-check="stop"]' : '[data-check]')].filter(mark => !mark.closest('[data-line]'))
  const rows = issues.filter(issue => issue.stop || !stop).map(({ path }) => { const dot = path.lastIndexOf('.'); return { path, line: keys.indexOf(path.slice(0, dot)), field: FIELDS.indexOf(path.slice(dot + 1)) } })
    .filter(item => item.line >= 0).sort((a, b) => a.line - b.line || a.field - b.field)
  const row = after?.closest<HTMLElement>('[data-line]')
  if (after && row) {
    // 型号、数量、单价下面的新型号和套装，排在序列号前面
    const line = keys.indexOf(row.dataset.line!), path = after.closest<HTMLElement>('[data-path]')?.dataset.path, field = path ? FIELDS.indexOf(path.slice(path.lastIndexOf('.') + 1)) : 2
    return (rows.find(item => item.line > line || item.line === line && item.field > field)?.path) ?? heads[0]?.dataset.path ?? rows[0]?.path
  }
  const head = after ? heads.find(mark => !mark.contains(after) && after.compareDocumentPosition(mark) & Node.DOCUMENT_POSITION_FOLLOWING) : heads[0]
  return head?.dataset.path ?? rows[0]?.path ?? heads[0]?.dataset.path
}
/** 把光标带过去。 */
function focusPath(root: HTMLElement | null, path: string) {
  const mark = [...root?.querySelectorAll<HTMLElement>('[data-path]') ?? []].find(item => item.dataset.path === path)
  mark?.closest('details')?.setAttribute('open', '')
  const at = mark?.querySelector<HTMLElement>('input, select, textarea') ?? mark?.querySelector<HTMLElement>('button') ?? mark
  at?.focus({ preventScroll: true })
  at?.scrollIntoView?.({ block: 'center' })
}

export function ReviewFrame({ document: doc, viewer, issues, pages, total, complete, submitLabel, busy, uncertain, error, onSubmit, children }: {
  document: DocDetail | null; viewer: ReactNode; issues: Issue[]; pages: LinePages; total: Money; complete: boolean
  submitLabel: string; busy: boolean; uncertain: boolean; error: string; onSubmit: () => void; children: ReactNode
}) {
  const form = useRef<HTMLFormElement>(null), last = useRef<Element | null>(null)
  // 要看的那一行可能在别的页：先翻过去，画出来了、还没显示时就带光标，不闪
  const [target, setTarget] = useState<{ path: string } | null>(null)
  const goTo = (stop = false, after?: Element | null) => {
    const path = nextPath(form.current!, issues, pages.keys, stop, after)
    if (!path) return
    if (path.includes('.')) pages.reveal(path.slice(0, path.lastIndexOf('.')))
    setTarget({ path })
  }
  useLayoutEffect(() => { if (target) focusPath(form.current, target.path) }, [target])
  // 只在刚打开时带一次，人在填的时候不抢光标
  useLayoutEffect(() => goTo(), [])
  const inFields = (node: Element | null) => node && form.current?.contains(node) && !node.closest('.stock-look') ? node : null
  const opened = [...doc?.used_by.filter(slip => slip.status === 'ACTIVE') ?? [], ...doc?.duplicates ?? []]
  const submit = () => { if (issues.some(issue => issue.stop)) goTo(true); else onSubmit() }
  return <div className="stock-review" data-viewer={viewer ? '' : undefined}>
    {viewer}
    <form ref={form} className="stock-form" noValidate onSubmit={event => { event.preventDefault(); if (!busy && event.target === event.currentTarget) submit() }}
      onBlur={event => { last.current = inFields(event.target) ?? last.current }}
      // 扫码枪和回车不能把整张单交上去，只有点按钮才算
      onKeyDown={event => { if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault() }}>
      {issues.length > 0 && <div className="stock-look" role="status"><span>要看 {issues.length} 处</span><Button size="sm" onClick={() => goTo(false, inFields(window.document.activeElement) ?? last.current)}>下一处</Button></div>}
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
