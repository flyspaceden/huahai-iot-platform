import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { webcrypto } from 'node:crypto'
import { parsePondDocuments, loadPondOriginal, documentFilename } from './pondDocumentData'
import { documentFrame as frame, documentPage, pondDocument } from './pondDocument.fixtures'
import { pondIds } from './screenPond.fixtures'
const http = vi.hoisted(() => ({ blob: vi.fn() }))
vi.mock('./api/http', () => ({ requestScreenDocumentBlob: http.blob }))
beforeEach(() => { http.blob.mockReset(); vi.stubGlobal('crypto', webcrypto) })
afterEach(() => vi.unstubAllGlobals())
describe('pond document response boundary', () => {
  it('accepts current pond originals without inventing a test result', () => {
    const p = documentPage(); expect(parsePondDocuments(p, frame, pondIds.a)).toEqual(p)
    expect(p.items[0]).not.toHaveProperty('pass')
  })
  it.each([
    { unit_id: pondIds.b }, { read_only: false }, { viewer_id: pondIds.viewerB }, { has_more: true, next_cursor: null },
  ])('rejects stale or foreign list context %j', patch => expect(() => parsePondDocuments({ ...documentPage(), ...patch }, frame, pondIds.a)).toThrow())
  it.each([
    { download_path: 'https://foreign.example/file' }, { content_type: 'text/html' }, { current_version: 2 }, { sha256: 'unknown' }, { byte_size: 0 },
  ])('rejects mismatched original metadata %j', patch => expect(() => parsePondDocuments(documentPage([pondDocument(patch as never)]), frame, pondIds.a)).toThrow())
  it('rejects repeated document IDs', () => expect(() => parsePondDocuments(documentPage([pondDocument(),pondDocument()]), frame, pondIds.a)).toThrow())
})
function testBlob(bytes: Uint8Array, type: string): Blob {
  const buffer = new ArrayBuffer(bytes.byteLength)
  new Uint8Array(buffer).set(bytes)
  const blob = new Blob([buffer], { type })
  Object.defineProperty(blob, 'arrayBuffer', { value: async () => buffer.slice(0) })
  return blob
}
async function fileFixture() {
  const bytes = new TextEncoder().encode('%PDF-synthetic-original')
  const sha256 = Array.from(new Uint8Array(await webcrypto.subtle.digest('SHA-256',bytes)), byte => byte.toString(16).padStart(2,'0')).join('')
  const item = pondDocument({ sha256, byte_size: bytes.byteLength })
  const headers = new Headers({ 'Content-Type': item.content_type, 'X-Screen-Scope-Fingerprint': frame.scope_fingerprint, 'X-Screen-Organization-Id': frame.organization_id, 'X-Screen-Station-Id': frame.station_id, 'X-Screen-Unit-Id': pondIds.a, 'X-Document-Id': item.document_id, 'X-Document-Version': '1', 'X-Document-Current-Version': '1', 'X-Asset-Id': item.asset_id, 'X-Content-SHA256': item.sha256 })
  const blob = testBlob(bytes, item.content_type)
  return { item, headers, blob }
}
describe('private original validation', () => {
  it('confirms exact bytes and supports fixed older versions after a later edit', async () => {
    const f = await fileFixture(); f.headers.set('X-Document-Current-Version','2'); http.blob.mockResolvedValue(f)
    const result = await loadPondOriginal(frame,pondIds.a,f.item,new AbortController().signal)
    expect(result.blob).toBe(f.blob); expect(result.currentVersion).toBe(2)
    expect(http.blob.mock.calls[0][0]).toBe(f.item.download_path)
  })
  it.each(['X-Screen-Unit-Id','X-Screen-Scope-Fingerprint','X-Document-Id','X-Asset-Id','X-Content-SHA256','Content-Type'])('blocks wrong %s',async header => {
    const f = await fileFixture(); f.headers.set(header,'wrong'); http.blob.mockResolvedValue(f)
    await expect(loadPondOriginal(frame,pondIds.a,f.item,new AbortController().signal)).rejects.toThrow()
  })
  it('blocks changed bytes even when size and signed metadata match',async () => {
    const f = await fileFixture(); http.blob.mockResolvedValue({...f,blob:testBlob(new TextEncoder().encode('x'.repeat(f.item.byte_size)), 'application/pdf')})
    await expect(loadPondOriginal(frame,pondIds.a,f.item,new AbortController().signal)).rejects.toThrow('原件校验未通过')
  })
  it('uses a file basename instead of an input path', () => expect(documentFilename(pondDocument({filename:'../folder/原报告.pdf'}))).toBe('原报告.pdf'))
})
