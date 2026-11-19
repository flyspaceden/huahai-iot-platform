import type { PhotoCorrectionDraft } from './photoCorrectionDraft'
import { Button } from './design'

export default function FarmPhotoCorrectionRecovery({ draft, error, decision, busy, onRestore, onDiscard, onReload }: {
  draft: PhotoCorrectionDraft | null; error: string; decision: boolean; busy: boolean;
  onRestore: () => void; onDiscard: () => void; onReload: () => void;
}) {
  if (error) return <section aria-label="照片更正草稿"><p role="alert">{error}</p><Button disabled={busy} onClick={onReload}>重新读取照片更正草稿</Button></section>
  if (draft?.state !== 'REJECTED') return null
  return <section aria-label="照片更正草稿"><p role="status">{decision ? '上次更正明确未保存，草稿仍在。恢复后请按当前照片版本核对，再提交新操作。' : '本次更正未保存，草稿已保留；关闭后重新进入仍可恢复。'}</p>{decision && <div className="farm-actions"><Button disabled={busy} onClick={onRestore}>恢复未保存的照片草稿</Button><Button variant="text" size="sm" disabled={busy} onClick={onDiscard}>放弃这份照片草稿</Button></div>}</section>
}
