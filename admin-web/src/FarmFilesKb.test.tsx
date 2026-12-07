import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmFiles from './FarmFiles'
import type { FarmClient } from './api/farm'

const img = (n: string) => new File(['x'], n, { type: 'image/jpeg' })
const choose = (files: File[]) => fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files } })
const LIMIT_TEXT = '最多3张照片，每张限20MB，支持JPEG、PNG。'

it('识别照片只收 JPEG/PNG、可多选', () => {
  render(<FarmFiles client={{} as FarmClient} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={vi.fn()} />)
  const input = screen.getByLabelText('选择上传文件')
  expect(screen.getByRole('region', { name: '上传识别照片' })).toBeVisible()
  expect(screen.getByText('选择识别照片')).toBeVisible()
  expect(input).toHaveAttribute('accept', 'image/jpeg,image/png'); expect(input).toHaveAttribute('multiple')
})
it('超过 3 张或含 PDF 时拒绝并提示', () => {
  render(<FarmFiles client={{} as FarmClient} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={vi.fn()} />)
  choose([img('1.jpg'), img('2.jpg'), img('3.jpg'), img('4.jpg')])
  expect(screen.getByRole('alert')).toHaveTextContent(LIMIT_TEXT)
  expect(screen.queryByRole('button', { name: '上传并校验' })).not.toBeInTheDocument()
  choose([new File(['%PDF'], 'a.pdf', { type: 'application/pdf' })])
  expect(screen.getByRole('alert')).toHaveTextContent(LIMIT_TEXT)
  expect(screen.queryByRole('button', { name: '上传并校验' })).not.toBeInTheDocument()
})
it('已选 2 张后再选 2 张也拒绝', () => {
  render(<FarmFiles client={{} as FarmClient} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={vi.fn()} />)
  choose([img('1.jpg'), img('2.jpg')])
  expect(screen.getAllByRole('button', { name: '上传并校验' })).toHaveLength(2)
  choose([img('3.jpg'), img('4.jpg')])
  expect(screen.getByRole('alert')).toHaveTextContent(LIMIT_TEXT)
  expect(screen.getAllByRole('button', { name: '上传并校验' })).toHaveLength(2)
})

const assetId = '10000000-0000-4000-8000-000000000001', digest = '00'.repeat(32)
beforeEach(() => { const randomUUID = globalThis.crypto.randomUUID.bind(globalThis.crypto); vi.stubGlobal('crypto', { randomUUID, subtle: { digest: vi.fn().mockResolvedValue(new Uint8Array(32).buffer) } }) })
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })
it('上传票据带 purpose KB_RECOGNITION', async () => {
  let lastBody: Record<string, unknown> = {}
  const request = vi.fn().mockImplementation(async (path: string, _method: string, body?: Record<string, unknown>) => {
    if (path.endsWith('/upload-tickets')) { lastBody = body!; return { asset_id: assetId, upload_url: '/api/iot/farm/v1/organizations/A/media/' + assetId + '/content', upload_method: 'PUT', upload_state: 'PENDING' } }
    if (path.endsWith('/complete')) return { asset_id: assetId, upload_state: 'VERIFIED', byte_size: lastBody.byte_size, sha256: digest }
    throw new Error('意外请求')
  }), upload = vi.fn().mockResolvedValue({}), onUploaded = vi.fn()
  const client = { request, upload, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient
  render(<FarmFiles client={client} company="A" purpose="KB_RECOGNITION" maxFiles={3} onUploaded={onUploaded} />)
  const photo = img('病鱼.jpg'); Object.defineProperty(photo, 'arrayBuffer', { value: vi.fn().mockResolvedValue(new Uint8Array(photo.size).buffer) })
  choose([photo]); fireEvent.click(screen.getByRole('button', { name: '上传并校验' }))
  await waitFor(() => expect(onUploaded).toHaveBeenCalledWith({ asset_id: assetId, name: '病鱼.jpg', content_type: 'image/jpeg' }))
  const ticket = request.mock.calls.find(([path]) => path.endsWith('/upload-tickets'))!
  expect(ticket[2]).toMatchObject({ purpose: 'KB_RECOGNITION', content_type: 'image/jpeg' })
})
