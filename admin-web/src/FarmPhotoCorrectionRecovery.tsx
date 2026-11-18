import type { PhotoCorrectionDraft } from './photoCorrectionDraft'

export default function FarmPhotoCorrectionRecovery({ draft, error, decision, busy, onRestore, onDiscard, onReload }: {
  draft: PhotoCorrectionDraft | null; error: string; decision: boolean; busy: boolean;
  onRestore: () => void; onDiscard: () => void; onReload: () => void;
}) {
  if (error) return <section aria-label="照片更正草稿"><p role="alert">{error}</p><button type="button" className="secondary" disabled={busy} onClick={onReload}>重新读取照片更正草稿</button></section>
  if (draft?.state !== 'REJECTED') return null
  return <section aria-label="照片更正草稿"><p role="status">{decision ? '上次更正明确未保存，草稿仍在。恢复后请按当前照片版本核对，再提交新操作。' : '本次更正未保存，草稿已保留；关闭后重新进入仍可恢复。'}</p>{decision && <div className="farm-actions"><button type="button" className="secondary" disabled={busy} onClick={onRestore}>恢复未保存的照片草稿</button><button type="button" className="text-button" disabled={busy} onClick={onDiscard}>放弃这份照片草稿</button></div>}</section>
}
