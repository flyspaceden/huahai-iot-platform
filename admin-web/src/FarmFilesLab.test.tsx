import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import FarmFiles from './FarmFiles'
import { FarmRequestError, type FarmClient } from './api/farm'
const client = {} as FarmClient
it('检测原件使用单文件入口，支持PDF和图片', () => {
  render(<FarmFiles client={client} company="A" purpose="LAB_REPORT" onUploaded={vi.fn()} />)
  const input = screen.getByLabelText('选择上传文件')
  expect(screen.getByRole('region', { name: '上传检测原件' })).toBeVisible(); expect(input).not.toHaveAttribute('multiple'); expect(input).toHaveAttribute('accept', 'application/pdf,image/jpeg,image/png')
})
it('拒绝不支持原件和一次多份，错误文案使用中文', () => {
  render(<FarmFiles client={client} company="A" purpose="LAB_REPORT" onUploaded={vi.fn()} />)
  fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [new File(['bad'], '文件.txt', { type: 'text/plain' })] } })
  expect(screen.getByRole('alert')).toHaveTextContent('支持JPEG、PNG和PDF'); expect(screen.queryByRole('button', { name: '上传并校验' })).not.toBeInTheDocument()
})
it('普通文件整理保留多文件入口，不改变已有功能', () => {
  render(<FarmFiles client={client} company="A" purpose="DOCUMENT" onUploaded={vi.fn()} />)
  expect(screen.getByLabelText('选择上传文件')).toHaveAttribute('multiple'); expect(screen.getByRole('region', { name: '整理文件' })).toBeVisible()
})

const assetId = '10000000-0000-4000-8000-000000000001', digest = '00'.repeat(32)
function file() {
  const value = new File(['%PDF-test'], '机构检测.pdf', { type: 'application/pdf' })
  Object.defineProperty(value, 'arrayBuffer', { value: vi.fn().mockResolvedValue(new Uint8Array(value.size).buffer), configurable: true })
  return value
}
function uploadFixture({ lost = false, receiptStatus = 200, ticketPatch = {} as Record<string, unknown>, initialVerified = false } = {}) {
  let verified = initialVerified, lastBody: Record<string, unknown> = {}
  const request = vi.fn().mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (path.endsWith('/bootstrap')) return { member: { user_id: 'actor' } }
    if (path.endsWith('/quality-report-options')) return { unit_options: [{ unit_id: 'pond', can_edit_lab: true }], batch_options: [], permissions: { can_edit_lab: true } }
    if (path.endsWith('/upload-tickets')) { lastBody = body!; return { asset_id: assetId, upload_url: '/api/iot/farm/v1/organizations/A/media/' + assetId + '/content', upload_method: 'PUT', upload_state: verified ? 'VERIFIED' : 'PENDING', client_asset_id: body!.client_asset_id, uploaded_by: 'actor', organization_id: 'A', content_type: body!.content_type, byte_size: body!.byte_size, sha256: body!.sha256, ...ticketPatch } }
    if (path.endsWith('/complete') && method === 'POST') { verified = true; if (lost) throw new FarmRequestError('NETWORK_UNAVAILABLE', '完成回执未收到'); return { asset_id: assetId, upload_state: 'VERIFIED', byte_size: lastBody.byte_size, sha256: digest } }
    if (path.includes('/sync/receipts/')) { if (receiptStatus !== 200) throw new FarmRequestError(receiptStatus === 404 ? 'RESOURCE_NOT_FOUND' : 'SCOPE_FORBIDDEN', '暂不能核对', receiptStatus); return { asset_id: assetId, upload_state: 'VERIFIED', byte_size: lastBody.byte_size, sha256: digest } }
    throw new Error('意外请求')
  }), upload = vi.fn().mockResolvedValue({}), onUploaded = vi.fn(), onUnresolved = vi.fn()
  return { request, upload, onUploaded, onUnresolved, client: { request, upload, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}
beforeEach(() => { sessionStorage.clear(); const randomUUID = globalThis.crypto.randomUUID.bind(globalThis.crypto); vi.stubGlobal('crypto', { randomUUID, subtle: { digest: vi.fn().mockResolvedValue(new Uint8Array(32).buffer) } }) })
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })
function choose(value = file()) { fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [value] } }); return value }
it('完成回执丢失后仅GET原回执和同票据VERIFIED，绝不重发PUT/complete', async () => {
  const h = uploadFixture({ lost: true }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} onUnresolvedChange={h.onUnresolved} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' }))
  fireEvent.click(await screen.findByRole('button', { name: '核对原上传' })); await waitFor(() => expect(h.onUploaded).toHaveBeenCalledOnce())
  expect(h.upload).toHaveBeenCalledOnce(); const completes = h.request.mock.calls.filter(([path, method]) => path.endsWith('/complete') && method === 'POST'); expect(completes).toHaveLength(1)
  const original = completes[0][2]; expect(h.request).toHaveBeenCalledWith('/organizations/A/sync/receipts/' + original.client_command_id, 'GET', undefined, expect.any(AbortSignal)); expect(h.onUnresolved).toHaveBeenNthCalledWith(1, true); expect(h.onUnresolved).toHaveBeenLastCalledWith(false)
  const tickets = h.request.mock.calls.filter(([path]) => path.endsWith('/upload-tickets')); expect(tickets[1][2]).toEqual(tickets[0][2])
})
it('complete回执404只允许同client_asset票据核对，VERIFIED才复用', async () => {
  const h = uploadFixture({ lost: true, receiptStatus: 404 }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); fireEvent.click(await screen.findByRole('button', { name: '核对原上传' })); await waitFor(() => expect(h.onUploaded).toHaveBeenCalledOnce()); expect(h.upload).toHaveBeenCalledOnce(); expect(h.request.mock.calls.filter(([path]) => path.endsWith('/complete'))).toHaveLength(1)
})
it('complete回执403保留未决，不继续取票或重复上传', async () => {
  const h = uploadFixture({ lost: true, receiptStatus: 403 }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); fireEvent.click(await screen.findByRole('button', { name: '核对原上传' })); await waitFor(() => expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(true)); expect(h.onUploaded).not.toHaveBeenCalled(); expect(h.request.mock.calls.filter(([path]) => path.endsWith('/upload-tickets'))).toHaveLength(1); expect(h.upload).toHaveBeenCalledOnce()
})
it.each(['uploaded_by', 'organization_id', 'content_type', 'sha256', 'client_asset_id', 'byte_size'])('VERIFIED票据%s不匹配时不能复用或上传', async key => {
  const h = uploadFixture({ initialVerified: true, ticketPatch: { [key]: key === 'byte_size' ? 999 : 'other' } }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); expect(await screen.findByRole('alert')).toHaveTextContent('票据未确认归属及原始字节'); expect(h.onUploaded).not.toHaveBeenCalled(); expect(h.upload).not.toHaveBeenCalled(); expect(h.request.mock.calls.some(([path]) => path.endsWith('/complete'))).toBe(false)
})
it('哈希/本机读取预检失败不标网络未决，修好后仍可首次提交', async () => {
  const h = uploadFixture(), local = file(); const reader = vi.fn().mockRejectedValueOnce(new Error('本机文件尚未读到')).mockResolvedValue(new Uint8Array(local.size).buffer); Object.defineProperty(local, 'arrayBuffer', { value: reader })
  render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} onUnresolvedChange={h.onUnresolved} />); choose(local); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); fireEvent.click(await screen.findByRole('button', { name: '用原文件重试' })); await waitFor(() => expect(h.onUploaded).toHaveBeenCalledOnce()); expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(false); expect(h.upload).toHaveBeenCalledOnce(); expect(h.onUnresolved.mock.calls).toEqual([[true], [false]])
})
it('未决文件切账号后不能借新身份续传，旧owner不从票据自证', async () => {
  const h = uploadFixture(), props = { client: h.client, company: 'A', userId: 'actor', purpose: 'LAB_REPORT' as const, onUploaded: h.onUploaded }
  const view = render(<FarmFiles {...props} />); choose(); view.rerender(<FarmFiles {...props} userId="other" />); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); expect(await screen.findByRole('alert')).toHaveTextContent('原账号和原公司'); expect(h.request).not.toHaveBeenCalled(); expect(h.upload).not.toHaveBeenCalled()
})
it('恢复票据仍为PENDING时不补PUT或complete，不能据404推断未执行', async () => {
  const h = uploadFixture({ lost: true, receiptStatus: 404, ticketPatch: { upload_state: 'PENDING' } }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); fireEvent.click(await screen.findByRole('button', { name: '核对原上传' })); await screen.findByText(/原上传尚未确认，文件仍保留/); expect(h.upload).toHaveBeenCalledOnce(); expect(h.request.mock.calls.filter(([path]) => path.endsWith('/complete'))).toHaveLength(1); expect(h.onUploaded).not.toHaveBeenCalled()
})
it('原DOCUMENT上传不增加LAB owner和恢复门槛', async () => {
  const h = uploadFixture(); render(<FarmFiles client={h.client} company="A" purpose="DOCUMENT" onUploaded={h.onUploaded} onUnresolvedChange={h.onUnresolved} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await waitFor(() => expect(h.onUploaded).toHaveBeenCalledOnce()); expect(h.onUnresolved).not.toHaveBeenCalled(); expect(h.upload).toHaveBeenCalledOnce(); expect(h.request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(false)
})
it('首次complete明确422校验拒绝归档原失败，换文件才新ID且不再发送旧complete', async () => {
  const asset2 = '20000000-0000-4000-8000-000000000002'; let metadata: Record<string, unknown> = {}, tickets = 0, currentAsset = assetId
  const request = vi.fn().mockImplementation(async (path: string, _method: string, body?: Record<string, unknown>) => {
    if (path.endsWith('/upload-tickets')) { metadata = body!; currentAsset = ++tickets === 1 ? assetId : asset2; return { asset_id: currentAsset, upload_url: '/api/iot/farm/v1/organizations/A/media/' + currentAsset + '/content', upload_method: 'PUT', upload_state: 'PENDING', client_asset_id: body!.client_asset_id, uploaded_by: 'actor', organization_id: 'A', content_type: body!.content_type, byte_size: body!.byte_size, sha256: digest } }
    if (path.includes(assetId + '/complete')) throw new FarmRequestError('VALIDATION_FAILED', '文件内容与类型不一致', 422)
    return { asset_id: currentAsset, upload_state: 'VERIFIED', byte_size: metadata.byte_size, sha256: digest }
  }), upload = vi.fn().mockResolvedValue({}), onUploaded = vi.fn(), unresolved = vi.fn(), client = { request, upload, organizationPath: (_: string, path: string) => '/organizations/A' + path } as unknown as FarmClient
  render(<FarmFiles client={client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={onUploaded} onUnresolvedChange={unresolved} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await screen.findByText('原件校验未通过，请重新选择文件'); expect(screen.getByLabelText('选择上传文件')).toBeEnabled(); expect(onUploaded).not.toHaveBeenCalled(); expect(unresolved).toHaveBeenLastCalledWith(false)
  const archived = JSON.parse(sessionStorage.getItem('farm:lab-upload-rejected:actor:A')!); expect(archived[0]).toMatchObject({ asset_id: assetId, outcome: 'VALIDATION_REJECTED', sha256: digest }); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await waitFor(() => expect(onUploaded).toHaveBeenCalledWith(expect.objectContaining({ asset_id: asset2 })))
  expect(request.mock.calls.filter(([path]) => path.includes(assetId + '/complete'))).toHaveLength(1); const requested = request.mock.calls.filter(([path]) => path.endsWith('/upload-tickets')); expect(requested[1][2]!.client_asset_id).not.toBe(requested[0][2]!.client_asset_id); expect(screen.getByText('原件校验未通过，请重新选择文件')).toBeInTheDocument(); expect(request.mock.calls.some(([path]) => path.includes('/sync/receipts/'))).toBe(false)
})
it('已知拒绝归档失败仍保留，保存失败记录只写本机不重发网络', async () => {
  const h = uploadFixture(); h.request.mockImplementation(async (path: string, _method: string, body?: Record<string, unknown>) => { if (path.endsWith('/upload-tickets')) return { asset_id: assetId, client_asset_id: body!.client_asset_id, uploaded_by: 'actor', organization_id: 'A', content_type: body!.content_type, byte_size: body!.byte_size, sha256: digest, upload_state: 'UPLOADED', upload_url: '/api/iot/farm/v1/organizations/A/media/' + assetId + '/content', upload_method: 'PUT' }; throw new FarmRequestError('VALIDATION_FAILED', '文件内容与类型不一致', 422) })
  const store = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new Error('空间不足') }); render(<FarmFiles client={h.client} company="A" userId="actor" purpose="LAB_REPORT" onUploaded={h.onUploaded} onUnresolvedChange={h.onUnresolved} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await screen.findByRole('button', { name: '保存失败记录' }); expect(screen.getByLabelText('选择上传文件')).toBeDisabled(); const calls = h.request.mock.calls.length; store.mockRestore(); fireEvent.click(screen.getByRole('button', { name: '保存失败记录' })); await screen.findByText('原件校验未通过，请重新选择文件'); expect(h.request).toHaveBeenCalledTimes(calls); expect(h.onUnresolved).toHaveBeenLastCalledWith(false); expect(h.onUploaded).not.toHaveBeenCalled()
})
it.each(['PENDING', 'UPLOADED', 'VERIFIED'])('明确继续%s原件保持原票据指纹与complete编号', async state => {
  const h = uploadFixture({ lost: true, receiptStatus: 404 }), base = h.request.getMockImplementation()!
  let resumed = false
  h.request.mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (path.endsWith('/upload-tickets') && resumed) return { ...await base(path, method, body), upload_state: state }
    if (path.endsWith('/complete') && resumed) return { asset_id: assetId, upload_state: 'VERIFIED', sha256: digest, byte_size: file().size }
    return base(path, method, body)
  })
  render(<FarmFiles client={h.client} company="A" userId="actor" labTarget={{ unit_id: 'pond', batch_id: null }} purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await screen.findByRole('button', { name: '核对原上传' }); resumed = true
  fireEvent.click(screen.getByRole('button', { name: '继续本次上传' })); await waitFor(() => expect(h.onUploaded).toHaveBeenCalledOnce())
  const tickets = h.request.mock.calls.filter(([path]) => path.endsWith('/upload-tickets')); expect(tickets).toHaveLength(2); expect(tickets[1][2]).toEqual(tickets[0][2])
  const complete = h.request.mock.calls.filter(([path]) => path.endsWith('/complete')); expect(complete).toHaveLength(state === 'VERIFIED' ? 1 : 2); if (state !== 'VERIFIED') expect(complete[1][2]).toEqual(complete[0][2])
  expect(h.upload).toHaveBeenCalledTimes(state === 'PENDING' ? 2 : 1)
})
it('明确续上传仍核当前目标权限，失权后不再领票或发送原字节', async () => {
  const h = uploadFixture({ lost: true, receiptStatus: 404 }), base = h.request.getMockImplementation()!
  h.request.mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => path.endsWith('/quality-report-options') ? { unit_options: [{ unit_id: 'pond', can_edit_lab: false }], batch_options: [], permissions: { can_edit_lab: true } } : base(path, method, body))
  render(<FarmFiles client={h.client} company="A" userId="actor" labTarget={{ unit_id: 'pond', batch_id: null }} purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); fireEvent.click(await screen.findByRole('button', { name: '继续本次上传' })); expect(await screen.findByRole('alert')).toHaveTextContent('没有此公司或资源的操作权限')
  expect(h.request.mock.calls.filter(([path]) => path.endsWith('/upload-tickets'))).toHaveLength(1); expect(h.upload).toHaveBeenCalledOnce(); expect(h.onUploaded).not.toHaveBeenCalled()
})
it('显式续complete实际422归档失败后恢复选件，GET422仍保原文件', async () => {
  const h = uploadFixture({ lost: true, receiptStatus: 404 }), base = h.request.getMockImplementation()!
  let resumed = false, get422 = true
  h.request.mockImplementation(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (resumed && path.includes('/sync/receipts/') && get422) throw new FarmRequestError('VALIDATION_FAILED', '回执尚不能判断', 422)
    if (resumed && path.endsWith('/upload-tickets')) return { ...await base(path, method, body), upload_state: 'UPLOADED' }
    if (resumed && path.endsWith('/complete')) throw new FarmRequestError('VALIDATION_FAILED', '原件校验拒绝', 422)
    return base(path, method, body)
  })
  render(<FarmFiles client={h.client} company="A" userId="actor" labTarget={{ unit_id: 'pond', batch_id: null }} purpose="LAB_REPORT" onUploaded={h.onUploaded} />); choose(); fireEvent.click(screen.getByRole('button', { name: '上传并校验' })); await screen.findByRole('button', { name: '核对原上传' }); resumed = true
  fireEvent.click(screen.getByRole('button', { name: '继续本次上传' })); await screen.findByText('回执尚不能判断'); expect(screen.getByLabelText('选择上传文件')).toBeDisabled(); expect(h.request.mock.calls.filter(([path]) => path.endsWith('/complete'))).toHaveLength(1)
  get422 = false; fireEvent.click(screen.getByRole('button', { name: '继续本次上传' })); await screen.findByText('原件校验未通过，请重新选择文件'); expect(screen.getByLabelText('选择上传文件')).toBeEnabled(); expect(h.upload).toHaveBeenCalledOnce(); expect(h.onUploaded).not.toHaveBeenCalled()
  const journal = JSON.parse(sessionStorage.getItem('farm:lab-upload-rejected:actor:A')!); expect(journal[0]).toMatchObject({ asset_id: assetId, complete_command_id: h.request.mock.calls.find(([path]) => path.endsWith('/complete'))![2].client_command_id, sha256: digest })
})

it('设计底子：自带样式类（不依赖农事页样式），文件名换行、状态用 Pill、操作用 design 按钮', () => {
  render(<FarmFiles client={client} company="A" purpose="PHOTO" onUploaded={vi.fn()} />)
  const region = screen.getByRole('region', { name: '上传照片' })
  expect(region).toHaveClass('farm-files')
  expect(screen.getByLabelText('选择上传文件')).toHaveClass('farm-files__input')
  fireEvent.change(screen.getByLabelText('选择上传文件'), { target: { files: [new File(['x'], '二号塘南侧增氧机叶轮异响现场照片（下午三点）.jpg', { type: 'image/jpeg' })] } })
  const name = screen.getByText('二号塘南侧增氧机叶轮异响现场照片（下午三点）.jpg')
  expect(name).toHaveClass('farm-files__name')
  const state = screen.getByText('尚未上传')
  expect(state.closest('.ds-pill')).toHaveClass('ds-pill--neutral')
  expect(screen.getByRole('button', { name: '上传并校验' })).toHaveClass('ds-btn')
  const css = readFileSync('src/farm-files.css', 'utf8')
  expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(/)
  expect(css).toMatch(/\.farm-files__name[^}]*overflow-wrap: anywhere/)
})
