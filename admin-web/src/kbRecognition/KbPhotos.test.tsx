import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, vi } from 'vitest'
import { FarmClient, FarmRequestError } from '../api/farm'
import { KbPhotos } from './KbPhotos'
import type { KbJobImage } from './kbRecognition.api'

const img = (index: number): KbJobImage => ({ index, asset_id: `30000000-0000-4000-8000-0000000000a${index}`, width: 3000, height: 4000 })
// jsdom 没有 revokeObjectURL，先补一个空实现再监视
beforeEach(() => { Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, writable: true, value: () => {} }) })
afterEach(() => { vi.restoreAllMocks() })

it('单张照片失败不影响其余内容并释放地址', async () => {
  const mediaUrl = vi.fn().mockResolvedValueOnce('blob:1').mockRejectedValueOnce(new FarmRequestError('MEDIA_ACCESS_EXPIRED', 'x', 403))
  const revoke = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const client = Object.assign(new FarmClient(), { mediaUrl })
  const { unmount } = render(<KbPhotos client={client} company="A" images={[img(1), img(2)]} title="识别照片" />)
  expect(await screen.findByAltText('识别照片 1')).toHaveAttribute('src', 'blob:1'); expect(await screen.findByText('照片暂时无法查看')).toBeVisible()
  unmount(); expect(revoke).toHaveBeenCalledWith('blob:1')
})
it('点开大图并可新窗口打开', async () => {
  vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
  const client = Object.assign(new FarmClient(), { mediaUrl: vi.fn().mockResolvedValue('blob:1') })
  render(<KbPhotos client={client} company="A" images={[img(1)]} title="识别照片" />)
  await screen.findByAltText('识别照片 1')
  fireEvent.click(screen.getByRole('button', { name: '查看第 1 张大图' }))
  const dialog = screen.getByRole('dialog', { name: '识别照片 1' })
  expect(within(dialog).getByRole('img')).toHaveAttribute('src', 'blob:1')
  const link = within(dialog).getByRole('link', { name: '在新窗口打开原图' })
  expect(link).toHaveAttribute('href', 'blob:1'); expect(link).toHaveAttribute('target', '_blank'); expect(link).toHaveAttribute('rel', 'noreferrer')
})
