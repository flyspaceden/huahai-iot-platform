import { webcrypto } from 'node:crypto'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import SensorDocumentUploader, { type DocumentCheckpoint } from './SensorDocumentUploader'
const { read, mutate } = vi.hoisted(() => ({ read: vi.fn(), mutate: vi.fn() }))
vi.mock('./api', () => ({ adminApi: { mode: 'api', read, mutate } }))
beforeEach(() => { vi.stubGlobal('crypto', webcrypto); read.mockReset(); mutate.mockReset() })
afterEach(() => vi.unstubAllGlobals())
it('restores the current uploaded document and retries an uncertain parse with the same key, without uploading or invoking a model again', async () => {
  const doc = { document_id: 'doc1', original_filename: 'current.pdf', revision: 1, media_type: 'application/pdf', state: 'READY' }
  read.mockImplementation((path: string) => Promise.resolve(path.includes('batches') ? [] : [doc]))
  mutate.mockImplementation(async (path: string) => { if (path === '/sensor-documents') return doc; throw new Error('parse reply lost') })
  let checkpoint: DocumentCheckpoint | undefined
  const view = render(<SensorDocumentUploader organizationId="org1" canEdit taskMode onDraft={() => {}} onCheckpoint={value => { checkpoint = value }} />)
  fireEvent.change(screen.getByLabelText('选择说明书文件'), { target: { files: [new File(['pdf'], 'current.pdf', { type: 'application/pdf' })] } })
  fireEvent.click(screen.getByRole('button', { name: '上传并解析说明书' }))
  await screen.findByRole('alert')
  expect(checkpoint?.ids).toEqual(['doc1'])
  const parse = mutate.mock.calls[1]
  view.unmount()
  render(<SensorDocumentUploader organizationId="org1" canEdit taskMode checkpoint={checkpoint} onDraft={() => {}} />)
  const button = await screen.findByRole('button', { name: '本地解析（不调用模型）' })
  expect(mutate).toHaveBeenCalledTimes(2)
  fireEvent.click(button)
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(3))
  expect(mutate.mock.calls[2]).toEqual(parse)
  expect(mutate.mock.calls.filter(c => c[0] === '/sensor-documents')).toHaveLength(1)
})
