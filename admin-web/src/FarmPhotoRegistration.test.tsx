import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import FarmPhotoRegistration from './FarmPhotoRegistration'
import { FarmRequestError, type FarmClient } from './api/farm'

vi.mock('./FarmFiles', () => ({ default: ({ onUploaded, disabled, onBusyChange }: { onUploaded: (file: { asset_id: string; name: string; content_type: string }) => void; disabled: boolean; onBusyChange: (busy: boolean) => void }) => <div><button disabled={disabled} onClick={() => onUploaded({ asset_id: 'asset-a', name: '巡塘照片.jpg', content_type: 'image/jpeg' })}>模拟完成第一张上传</button><button disabled={disabled} onClick={() => onUploaded({ asset_id: 'asset-b', name: '饲料照片.jpg', content_type: 'image/jpeg' })}>模拟完成第二张上传</button><button disabled={disabled} onClick={() => onBusyChange(true)}>模拟正在上传</button><button onClick={() => onBusyChange(false)}>模拟上传结束</button></div> }))
const clientFor = (request = vi.fn().mockResolvedValue({ photo_id: 'photo-a', record_id: 'record-a', revision: 1 })) => ({ request, organizationPath: (company: string, path: string) => `/organizations/${company}${path}` }) as unknown as FarmClient
const first = () => fireEvent.click(screen.getByRole('button', { name: '模拟完成第一张上传' }))
const category = (value = 'NORMAL') => fireEvent.change(screen.getByLabelText('照片类别'), { target: { value } })
const save = () => fireEvent.click(screen.getByRole('button', { name: '保存照片' }))

it('上传校验后直接填类别和备注，未知拍摄时间不使用上传时间且不自动保存', async () => {
  const client = clientFor(), saved = vi.fn()
  render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onSaved={saved} />)
  first(); expect(client.request).not.toHaveBeenCalled()
  expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a')
  expect(screen.getByLabelText('原拍摄时间')).toHaveValue('')
  category('MORTALITY'); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '现场发现死鱼' } }); save()
  await screen.findByText('照片已登记。')
  expect(client.request).toHaveBeenCalledWith('/organizations/A/photos', 'POST', { client_command_id: expect.any(String), asset_id: 'asset-a', capture_kind: 'ALBUM', time_source: 'UNKNOWN', category_code: 'MORTALITY', note: '现场发现死鱼' })
  expect(saved).toHaveBeenCalledOnce(); expect(screen.queryByRole('heading')).not.toBeInTheDocument(); expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
})

it('手工填原时间时明确USER_REPORTED并保留电脑时区换算', async () => {
  const client = clientFor(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed />)
  first(); category(); fireEvent.change(screen.getByLabelText('原拍摄时间'), { target: { value: '2026-10-20T08:30' } }); save()
  await screen.findByText('照片已登记。')
  expect(vi.mocked(client.request).mock.calls[0][2]).toMatchObject({ capture_at: new Date('2026-10-20T08:30').toISOString(), time_source: 'USER_REPORTED' })
})
it.each(['2026-03-08T02:30', '2026-11-01T01:30'])('新照片拒绝不存在或重复的本机时间%s，不提交并保留照片和输入', async captureAt => {
  const clock = vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({ ...new Intl.DateTimeFormat().resolvedOptions(), timeZone: 'America/New_York' })
  try {
    const client = clientFor(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed />)
    first(); category(); fireEvent.change(screen.getByLabelText('原拍摄时间'), { target: { value: captureAt } }); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '需要保留的原照片说明' } }); save()
    expect(await screen.findByText(/拍摄时间不存在或出现两次/)).toBeVisible(); expect(client.request).not.toHaveBeenCalled()
    expect(screen.getByLabelText('原拍摄时间')).toHaveValue(captureAt); expect(screen.getByLabelText('照片备注')).toHaveValue('需要保留的原照片说明'); expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a')
    fireEvent.change(screen.getByLabelText('原拍摄时间'), { target: { value: '2026-10-20T08:30' } }); save(); await screen.findByText('照片已登记。')
    expect(client.request).toHaveBeenCalledTimes(1); expect(vi.mocked(client.request).mock.calls[0][2]).toMatchObject({ capture_at: '2026-10-20T12:30:00.000Z', time_source: 'USER_REPORTED' })
  } finally { clock.mockRestore() }
})

it('多张上传不覆盖正在编辑的照片，各张草稿保留并逐张登记', async () => {
  const client = clientFor(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed />)
  first(); category('ABNORMAL'); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '第一张备注' } })
  fireEvent.click(screen.getByRole('button', { name: '模拟完成第二张上传' }))
  expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a'); expect(screen.getByLabelText('照片备注')).toHaveValue('第一张备注')
  fireEvent.change(screen.getByLabelText('待登记照片'), { target: { value: 'asset-b' } }); category('FEED'); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '第二张备注' } })
  fireEvent.change(screen.getByLabelText('待登记照片'), { target: { value: 'asset-a' } }); expect(screen.getByLabelText('照片备注')).toHaveValue('第一张备注'); expect(screen.getByLabelText('照片类别')).toHaveValue('ABNORMAL')
  save(); await screen.findByText('照片已登记。')
  expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-b'); expect(screen.getByLabelText('照片备注')).toHaveValue('第二张备注')
  expect(screen.getByText('待登记 1 张')).toBeVisible(); save()
  await waitFor(() => expect(client.request).toHaveBeenCalledTimes(2))
  expect(vi.mocked(client.request).mock.calls[1][2]).toMatchObject({ asset_id: 'asset-b', category_code: 'FEED', note: '第二张备注' })
})

it('重复上传回执不会重复排队，已经登记过的原件不会再次出现', async () => {
  const client = clientFor(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed />)
  first(); first(); expect(screen.getAllByRole('option', { name: '巡塘照片.jpg' })).toHaveLength(1)
  category(); save(); await screen.findByText('照片已登记。'); first()
  expect(screen.queryByLabelText('待登记照片')).not.toBeInTheDocument(); expect(client.request).toHaveBeenCalledTimes(1)
})

it.each(['NETWORK_UNAVAILABLE', 'HTTP_200'])('%s结果未知锁住全部草稿和选文件，原操作重试不生成新命令或重复登记', async code => {
  const request = vi.fn().mockRejectedValueOnce(new FarmRequestError(code, '回执未取得', code === 'HTTP_200' ? 200 : 0)).mockResolvedValueOnce({ photo_id: 'photo-a', revision: 1 }), pending = vi.fn()
  render(<FarmPhotoRegistration userId="actor-a" client={clientFor(request)} company="A" allowed onPendingChange={pending} />)
  first(); category(); save(); const retry = await screen.findByRole('button', { name: '用原操作重试照片登记' })
  expect(screen.getByLabelText('照片类别')).toBeDisabled(); expect(screen.getByLabelText('待登记照片')).toBeDisabled(); expect(screen.getByRole('button', { name: '模拟完成第二张上传' })).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(retry); await screen.findByText('照片已登记。'); expect(request.mock.calls[0][2]).toEqual(request.mock.calls[1][2]); expect(pending).toHaveBeenLastCalledWith(false)
})

it.each([{}, { photo_id: 'photo-a' }, { photo_id: 'photo-a', revision: 0 }])('不完整业务回执保持原命令和待登记照片%j', async response => {
  const request = vi.fn().mockResolvedValue(response), saved = vi.fn(); render(<FarmPhotoRegistration userId="actor-a" client={clientFor(request)} company="A" allowed onSaved={saved} />)
  first(); category(); save(); await screen.findByRole('button', { name: '用原操作重试照片登记' })
  expect(saved).not.toHaveBeenCalled(); expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a')
})

it('上传期间父级保持锁定，不允许保存登记', async () => {
  const client = clientFor(), pending = vi.fn(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onPendingChange={pending} />)
  first(); category(); fireEvent.click(screen.getByRole('button', { name: '模拟正在上传' }))
  expect(screen.getByRole('button', { name: '保存照片' })).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '模拟上传结束' })); expect(screen.getByRole('button', { name: '保存照片' })).toBeEnabled(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '移出本次登记' })); expect(pending).toHaveBeenLastCalledWith(false)
})

it('已上传待登记队列持续锁父导航，只有逐项明确移出才解除且不删除原件或保存事实', () => {
  const client = clientFor(), pending = vi.fn(); render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onPendingChange={pending} />)
  first(); category(); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '尚未登记的说明' } }); fireEvent.click(screen.getByRole('button', { name: '模拟完成第二张上传' }))
  expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '移出本次登记' })); expect(screen.getByText('待登记 1 张')).toBeVisible(); expect(pending).toHaveBeenLastCalledWith(true)
  fireEvent.click(screen.getByRole('button', { name: '移出本次登记' })); expect(screen.queryByLabelText('待登记照片')).not.toBeInTheDocument(); expect(pending).toHaveBeenLastCalledWith(false); expect(client.request).not.toHaveBeenCalled()
})

it('失权后仍显示只读照片草稿，明确移出后才能解除父导航锁', () => {
  const client = clientFor(), pending = vi.fn(), view = render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onPendingChange={pending} />)
  first(); category('FEED'); fireEvent.change(screen.getByLabelText('照片备注'), { target: { value: '原备注' } })
  view.rerender(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed={false} onPendingChange={pending} />)
  expect(screen.getByLabelText('照片备注')).toHaveValue('原备注'); expect(screen.getByLabelText('照片备注')).toBeDisabled(); expect(screen.getByRole('button', { name: '保存照片' })).toBeDisabled(); expect(pending).toHaveBeenLastCalledWith(true)
  expect(screen.getByRole('button', { name: '重新读取照片权限' })).toBeEnabled(); fireEvent.click(screen.getByRole('button', { name: '移出本次登记' })); expect(pending).toHaveBeenLastCalledWith(false)
})

it('未知写后401保留原UUID，其他账号bootstrap不能恢复，原账号恢复后原命令核对', async () => {
  let attempts = 0, actor = 'actor-b'
  const request = vi.fn().mockImplementation(async (path: string, _method?: string, _body?: unknown) => {
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: 'A' }, member: { user_id: actor, permissions: ['photos.submit'] } }
    if (++attempts === 1) throw new FarmRequestError('NETWORK_UNAVAILABLE', '断线')
    if (attempts === 2) throw new FarmRequestError('HTTP_401', '需要重新登录', 401)
    return { photo_id: 'photo-a', revision: 1 }
  })
  render(<FarmPhotoRegistration userId="actor-a" client={clientFor(request)} company="A" allowed />); first(); category(); save()
  fireEvent.click(await screen.findByRole('button', { name: '用原操作重试照片登记' })); await screen.findByRole('button', { name: '重新读取照片权限' })
  expect(screen.getByRole('button', { name: '移出本次登记' })).toBeDisabled(); expect(screen.getByRole('button', { name: '用原操作重试照片登记' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '重新读取照片权限' })); await screen.findByText('登录身份已变化，请恢复原账号后核对本次照片登记。'); expect(screen.getByRole('button', { name: '用原操作重试照片登记' })).toBeDisabled()
  actor = 'actor-a'; fireEvent.click(screen.getByRole('button', { name: '重新读取照片权限' })); await waitFor(() => expect(screen.getByRole('button', { name: '用原操作重试照片登记' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: '用原操作重试照片登记' })); await screen.findByText('照片已登记。')
  const writes = request.mock.calls.filter(([path]) => path.endsWith('/photos')); expect(writes).toHaveLength(3); expect(writes[0][2]).toEqual(writes[1][2]); expect(writes[0][2]).toEqual(writes[2][2])
})

it('保存中权限代次变化的晚回执不丢照片草稿，不当作成功，也不允许失权新写', async () => {
  let finish!: (value: unknown) => void
  const request = vi.fn().mockImplementation(() => new Promise(resolve => { finish = resolve })), saved = vi.fn(), client = clientFor(request), view = render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onSaved={saved} />)
  first(); category(); save(); view.rerender(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed={false} onSaved={saved} />)
  await act(async () => finish({ photo_id: 'photo-a', revision: 1 }))
  expect(saved).not.toHaveBeenCalled(); expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a'); expect(screen.getByRole('button', { name: '用原操作重试照片登记' })).toBeDisabled(); expect(screen.getByRole('button', { name: '重新读取照片权限' })).toBeEnabled()
})

it('只有查看权限时不显示上传表单，切换公司不会带入旧照片及迟到回执', async () => {
  let resolve!: (value: unknown) => void
  const request = vi.fn().mockImplementation(() => new Promise(value => { resolve = value })), client = clientFor(request), saved = vi.fn()
  const view = render(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed={false} onSaved={saved} />)
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
  view.rerender(<FarmPhotoRegistration userId="actor-a" client={client} company="A" allowed onSaved={saved} />)
  first(); category(); save()
  view.rerender(<FarmPhotoRegistration userId="actor-a" client={client} company="B" allowed onSaved={saved} />)
  expect(screen.queryByLabelText('待登记照片')).not.toBeInTheDocument()
  await act(async () => resolve({ photo_id: 'old-photo', revision: 1 }))
  expect(saved).not.toHaveBeenCalled(); expect(screen.queryByText('照片已登记。')).not.toBeInTheDocument()
  first(); category(); expect(screen.getByLabelText('待登记照片')).toHaveValue('asset-a')
})
