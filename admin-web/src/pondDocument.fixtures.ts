import { pondCatalog, pondIds } from './screenPond.fixtures'
import { documentPath, type PondDocument } from './pondDocumentData'
export const documentFrame = pondCatalog()
export function pondDocument(patch: Partial<PondDocument> = {}): PondDocument {
  const value = { document_id: 'd0000000-0000-4000-8000-000000000001', title: '药残安全检测报告', version: 1, current_version: 1, asset_id: 'e0000000-0000-4000-8000-000000000001', filename: '检测原件.pdf', content_type: 'application/pdf' as const, byte_size: 4, sha256: 'a'.repeat(64), created_at: '2026-11-13T01:00:00Z', download_path: '', category: 'LAB_REPORT' as const, scope_level: 'UNIT' as const, valid_until: null, ...patch }
  value.download_path ||= `${documentPath(documentFrame, pondIds.a)}/${value.document_id}/versions/${value.version}/original`
  return value
}
export function documentPage(items = [pondDocument()], unit = pondIds.a) { return { ...documentFrame, unit_id: unit, read_only: true, items, has_more: false, next_cursor: null } }
