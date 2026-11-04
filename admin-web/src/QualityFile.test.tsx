import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import QualityFile from './QualityFile'
import { FarmRequestError, type FarmClient } from './api/farm'

beforeEach(() => { Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() }); vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {}) })
afterEach(() => vi.restoreAllMocks())
it('只在点击时用安全客户端授权下载，不直接拼接原件URL', async () => {
  const mediaUrl = vi.fn().mockResolvedValue('blob:report')
  render(<QualityFile client={{ mediaUrl } as unknown as FarmClient} company="org" assetId="asset" name="养殖报告.pdf" label="查看报告" download />)
  expect(mediaUrl).not.toHaveBeenCalled(); fireEvent.click(screen.getByRole('button', { name: '查看报告' }))
  expect(await screen.findByTitle('养殖报告.pdf')).toHaveAttribute('src', 'blob:report')
  expect(mediaUrl).toHaveBeenCalledWith('org', 'asset', 'VIEW', expect.any(AbortSignal))
  fireEvent.click(screen.getByRole('button', { name: '下载 PDF' }))
  await waitFor(() => expect(mediaUrl).toHaveBeenCalledWith('org', 'asset', 'DOWNLOAD', expect.any(AbortSignal)))
})
it('切换公司、收起和撤权事件都移除原文件副本', async () => {
  const client = { mediaUrl: vi.fn().mockResolvedValue('blob:original') } as unknown as FarmClient
  const view = render(<QualityFile client={client} company="A" assetId="file" name="机构资料" />)
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); await screen.findByTitle('机构资料')
  act(() => window.dispatchEvent(new Event('huahai-permissions-changed')))
  expect(screen.queryByTitle('机构资料')).not.toBeInTheDocument(); expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:original')
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); await screen.findByTitle('机构资料')
  view.rerender(<QualityFile client={client} company="B" assetId="file-b" name="机构资料" />)
  expect(screen.queryByTitle('机构资料')).not.toBeInTheDocument()
})
it('权限拒绝保留中文失败态，不展示下载或旧原件', async () => {
  const client = { mediaUrl: vi.fn().mockRejectedValue(new FarmRequestError('SCOPE_FORBIDDEN', '无权查看', 403)) } as unknown as FarmClient
  render(<QualityFile client={client} company="A" assetId="file" name="机构资料" download />)
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); expect(await screen.findByRole('alert')).toHaveTextContent('当前账号没有此公司或资源的操作权限')
  expect(screen.queryByRole('link')).not.toBeInTheDocument(); expect(screen.queryByTitle('机构资料')).not.toBeInTheDocument()
})
it('延迟文件不能串到新公司的预览', async () => {
  let resolve!: (value: string) => void
  const client = { mediaUrl: vi.fn().mockImplementation(() => new Promise<string>(done => { resolve = done })) } as unknown as FarmClient
  const view = render(<QualityFile client={client} company="A" assetId="file" name="机构资料" />)
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); view.rerender(<QualityFile client={client} company="B" assetId="other" name="机构资料" />)
  await act(async () => resolve('blob:late'))
  await waitFor(() => expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:late')); expect(screen.queryByTitle('机构资料')).not.toBeInTheDocument()
})
it('检测照片使用图片预览，PDF使用文档预览', async () => {
  const client = { mediaUrl: vi.fn().mockResolvedValue('blob:image') } as unknown as FarmClient
  render(<QualityFile client={client} company="A" assetId="image" name="机构照片" contentType="image/png" />)
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); expect(await screen.findByRole('img', { name: '机构照片' })).toHaveAttribute('src', 'blob:image')
})
it('允许阅读但没有下载权限时只请求VIEW，不显示显式下载', async () => {
  const mediaUrl = vi.fn().mockResolvedValue('blob:view')
  render(<QualityFile client={{ mediaUrl } as unknown as FarmClient} company="A" assetId="pdf" name="报告" canView download={false} />)
  fireEvent.click(screen.getByRole('button', { name: '查看原件' })); await screen.findByTitle('报告')
  expect(mediaUrl).toHaveBeenCalledWith('A', 'pdf', 'VIEW', expect.any(AbortSignal)); expect(screen.queryByRole('button', { name: '下载 PDF' })).not.toBeInTheDocument()
})
