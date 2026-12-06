// 知识条目预览抽屉：动态加载目录后显示学名、症状、确认方法、图片；不显示用药。
import { useEffect, useState } from 'react'
import { Drawer, ErrorState, Loading } from '../design'
import type { KbEntryOption } from './kbKnowledgeCatalog'

type CatalogModule = typeof import('./kbKnowledgeCatalog')
type Loaded = { key: string; catalog: CatalogModule; entry: KbEntryOption | undefined } | { key: string; error: true }

export function KbEntryPreview({ target, onClose }: { target: { species_key: string; entry_id: string; name: string } | null; onClose: () => void }) {
  const [loaded, setLoaded] = useState<Loaded | null>(null)
  const [attempt, setAttempt] = useState(0)
  const key = target ? `${target.species_key}:${target.entry_id}` : ''

  useEffect(() => {
    if (!target) return
    let live = true
    import('./kbKnowledgeCatalog').then(catalog => {
      if (live) setLoaded({ key, catalog, entry: catalog.findKbEntry(target.species_key, target.entry_id) })
    }, () => { if (live) setLoaded({ key, error: true }) })
    return () => { live = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- key 已包含品种和条目编号
  }, [key, attempt])

  const current = loaded && loaded.key === key ? loaded : null
  let body
  if (!current) body = <Loading />
  else if ('error' in current) body = <ErrorState message="知识库资料加载失败，请重试。" onRetry={() => { setLoaded(null); setAttempt(n => n + 1) }} />
  else if (!current.entry) body = <p>该条目已不在当前知识库中</p>
  else {
    const { entry, catalog } = current
    body = <>
      {entry.latin && <p><em>{entry.latin}</em></p>}
      <catalog.PathogenImages key={key} entry={entry} />
      {entry.signs && <section><h4>症状</h4><p>{entry.signs}</p></section>}
      {entry.confirmation && <section><h4>确认方法</h4><p>{entry.confirmation}</p></section>}
      <p className="kb-preview-note">{target?.species_key === 'koi' ? '用药与详细资料请在小程序的锦鲤病害知识里查看' : '用药与详细资料请在大屏「病虫害知识库」查看'}</p>
    </>
  }
  return <Drawer open={Boolean(target)} onClose={onClose} title={target?.name ?? ''} size="lg">
    <div className="kb-preview">{body}</div>
  </Drawer>
}
