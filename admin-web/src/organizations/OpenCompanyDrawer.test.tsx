// 开通公司抽屉：三项表单、同一次打开沿用同一操作编号、结果不确定时“正在核对结果”、完成卡片。
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { useState } from 'react'
import OpenCompanyDrawer, { type PendingOpening } from './OpenCompanyDrawer'
import { AdminRequestError } from '../api/http'

const { mutate } = vi.hoisted(() => ({ mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: { mode: 'api', mutate } }))

const opened = { organization_id: 'org-new', name: '海丰水产', status: 'ACTIVE', version: 1, super_admin: { user_id: 'u-9', display_name: '示例负责人', phone_masked: '+86138****0000', reused: false } }

function fill(name = '海丰水产', admin = '示例负责人', phone = '13800000000') {
  fireEvent.change(screen.getByLabelText('公司名称'), { target: { value: name } })
  fireEvent.change(screen.getByLabelText('超级管理员姓名'), { target: { value: admin } })
  fireEvent.change(screen.getByLabelText('超级管理员手机号'), { target: { value: phone } })
}

beforeEach(() => { mutate.mockReset() })

it('submits three fields with one idempotency key and shows done card', async () => {
  mutate.mockResolvedValue(opened)
  const onOpened = vi.fn(), onEnter = vi.fn(), onClose = vi.fn()
  render(<OpenCompanyDrawer open onClose={onClose} onOpened={onOpened} onEnter={onEnter} />)
  expect(screen.getByRole('dialog', { name: '开通公司' })).toBeInTheDocument()
  expect(screen.getByRole('radio', { name: '水产养殖' })).toBeChecked()
  fill(' 海丰水产 ', '示例负责人', '138 0000 0000')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate).toHaveBeenCalledTimes(1)
  const [path, method, body, options] = mutate.mock.calls[0]
  expect([path, method, body]).toEqual(['/organizations/open', 'POST', { name: '海丰水产', super_admin_name: '示例负责人', super_admin_phone: '13800000000', business_type: 'AQUACULTURE' }])
  expect(options.idempotencyKey).toEqual(expect.any(String))
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
  expect(screen.getByText('示例负责人')).toBeVisible()
  expect(screen.getByText('138****0000')).toBeVisible()
  expect(screen.queryByText(/说明/)).not.toBeInTheDocument()
  expect(onOpened).toHaveBeenCalledWith(expect.objectContaining({ organizationId: 'org-new', name: '海丰水产' }))
  fireEvent.click(screen.getByRole('button', { name: '进入这家公司' }))
  expect(onEnter).toHaveBeenCalledWith(expect.objectContaining({ organizationId: 'org-new' }))
})

it('继续开通下一家：清空表单并换一个新的操作编号', async () => {
  mutate.mockResolvedValue(opened)
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  fireEvent.click(await screen.findByRole('button', { name: '继续开通下一家' }))
  expect(screen.getByLabelText('公司名称')).toHaveValue('')
  fill('东平渔业', '示例成员乙', '13900000000')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate).toHaveBeenCalledTimes(2)
  expect(mutate.mock.calls[1][3].idempotencyKey).not.toBe(mutate.mock.calls[0][3].idempotencyKey)
})

it('retry after network error reuses the same key', async () => {
  let finish!: (value: unknown) => void
  mutate.mockRejectedValueOnce(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'))
    .mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} checkDelaysMs={[0]} />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(await screen.findByText('正在核对结果…')).toBeVisible()
  expect(screen.getByLabelText('公司名称')).toHaveAttribute('readonly')
  await waitFor(() => expect(mutate).toHaveBeenCalledTimes(2))
  expect(mutate.mock.calls[1]).toEqual(mutate.mock.calls[0])
  await act(async () => { finish(opened) })
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
})

it('核对多次仍不确定：保留填写，按钮改为再次核对，仍用同一操作编号', async () => {
  mutate.mockRejectedValue(new AdminRequestError('ADMIN_HTTP_502', undefined, undefined, 502))
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} checkDelaysMs={[0]} />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  const again = await screen.findByRole('button', { name: '再次核对' })
  expect(screen.getByRole('alert')).toHaveTextContent('还不能确定是否已开通')
  expect(screen.getByLabelText('公司名称')).toHaveValue('海丰水产')
  mutate.mockResolvedValueOnce(opened)
  await act(async () => { fireEvent.click(again) })
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
  const keys = new Set(mutate.mock.calls.map(call => call[3].idempotencyKey))
  expect(keys.size).toBe(1)
})

it('invalid phone shows inline error and blocks submit', async () => {
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} />)
  fill('海丰水产', '示例负责人', '1380000')
  fireEvent.blur(screen.getByLabelText('超级管理员手机号'))
  expect(screen.getByText('请输入 11 位手机号')).toBeVisible()
  expect(screen.getByLabelText('超级管理员手机号')).toHaveAttribute('aria-invalid', 'true')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate).not.toHaveBeenCalled()
  fireEvent.change(screen.getByLabelText('公司名称'), { target: { value: '  ' } })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(screen.getByText('请填写公司名称')).toBeVisible()
  expect(mutate).not.toHaveBeenCalled()
})

it('错误说人话：停用人员的手机号与短信未配置', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('PHONE_BELONGS_TO_DISABLED', 'trace-1', '该手机号对应的人员已停用', 409))
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(await screen.findByRole('alert')).toHaveTextContent('这个手机号属于已停用的人员，暂时不能直接添加')
  mutate.mockRejectedValueOnce(new AdminRequestError('SMS_UNAVAILABLE', 'trace-2', 'x', 503))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(await screen.findByRole('alert')).toHaveTextContent('短信服务未配置，暂时不能开通')
  mutate.mockRejectedValueOnce(new AdminRequestError('PHONE_IDENTITY_CONFLICT', 'trace-3', '该手机号已关联其他账号，请联系平台处理。', 409))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  const alert = await screen.findByRole('alert')
  expect(alert).toHaveTextContent('该手机号已关联其他账号，请联系平台处理。')
  expect(alert.textContent).not.toMatch(/trace|编号/)
  mutate.mockRejectedValueOnce(new AdminRequestError('ADMIN_ACCOUNT_UNAVAILABLE', 'trace-4', 'unavailable', 409))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(await screen.findByRole('alert')).toHaveTextContent('这个手机号对应的账号已停用，暂时不能设为超级管理员')
})

it('公司名称重名时提示但仍可开通', async () => {
  mutate.mockResolvedValue(opened)
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} existingNames={['海丰水产']} />)
  fill()
  expect(screen.getByText('已有同名公司，仍可继续开通')).toBeVisible()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate).toHaveBeenCalledTimes(1)
})

/** 页面保管“结果未定的填写”，抽屉可关掉再打开。 */
function Harness() {
  const [open, setOpen] = useState(true)
  const [pending, setPending] = useState<PendingOpening | null>(null)
  return <>
    <button type="button" onClick={() => setOpen(true)}>再打开</button>
    <OpenCompanyDrawer open={open} onClose={() => setOpen(false)} onOpened={vi.fn()} onEnter={vi.fn()} checkDelaysMs={[0]} pending={pending} onPendingChange={setPending} />
  </>
}

it('结果未定时关掉抽屉再打开：沿用同一操作编号和填写内容接着核对，不会重复开通', async () => {
  mutate.mockRejectedValue(new AdminRequestError('ADMIN_NETWORK_UNAVAILABLE'))
  render(<Harness />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(await screen.findByRole('button', { name: '再次核对' })).toBeVisible()
  const firstKey = mutate.mock.calls[0][3].idempotencyKey
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  const calls = mutate.mock.calls.length
  let finish!: (value: unknown) => void
  mutate.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再打开' })) })
  // 再打开立即用同一编号核对，填写内容原样保留且只读
  expect(await screen.findByText('正在核对结果…')).toBeVisible()
  expect(screen.getByLabelText('公司名称')).toHaveValue('海丰水产')
  expect(screen.getByLabelText('超级管理员姓名')).toHaveValue('示例负责人')
  expect(screen.getByLabelText('超级管理员手机号')).toHaveValue('13800000000')
  expect(screen.getByLabelText('公司名称')).toHaveAttribute('readonly')
  expect(mutate.mock.calls.length).toBe(calls + 1)
  expect(mutate.mock.calls.at(-1)).toEqual(mutate.mock.calls[0])
  await act(async () => { finish(opened) })
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
  expect(new Set(mutate.mock.calls.map(call => call[3].idempotencyKey))).toEqual(new Set([firstKey]))
  // 有了明确结果后，“继续开通下一家”才换新编号；关掉再打开也是全新的空表单
  fireEvent.click(screen.getByRole('button', { name: '继续开通下一家' }))
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再打开' })) })
  expect(screen.getByLabelText('公司名称')).toHaveValue('')
  mutate.mockResolvedValueOnce(opened)
  fill('东平渔业', '示例成员乙', '13900000000')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate.mock.calls.at(-1)![3].idempotencyKey).not.toBe(firstKey)
})

it('结果未定时再打开、再次核对仍未定：停在“再次核对”，点击仍用同一编号', async () => {
  mutate.mockRejectedValue(new AdminRequestError('ADMIN_HTTP_502', undefined, undefined, 502))
  render(<Harness />)
  fill()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  await screen.findByRole('button', { name: '再次核对' })
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再打开' })) })
  const again = await screen.findByRole('button', { name: '再次核对' })
  await act(async () => { fireEvent.click(again) })
  await screen.findByRole('button', { name: '再次核对' })
  expect(new Set(mutate.mock.calls.map(call => call[3].idempotencyKey)).size).toBe(1)
})

it('公司类型选“锦鲤”：提交带 business_type=KOI，完成卡片显示类型；继续开通下一家恢复默认水产养殖', async () => {
  mutate.mockResolvedValue({ ...opened, business_type: 'KOI' })
  render(<OpenCompanyDrawer open onClose={vi.fn()} onOpened={vi.fn()} onEnter={vi.fn()} />)
  expect(screen.getByRole('group', { name: '公司类型' })).toBeInTheDocument()
  fill()
  fireEvent.click(screen.getByRole('radio', { name: '锦鲤' }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  expect(mutate.mock.calls[0][2]).toEqual({ name: '海丰水产', super_admin_name: '示例负责人', super_admin_phone: '13800000000', business_type: 'KOI' })
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
  expect(screen.getByText('锦鲤')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '继续开通下一家' }))
  expect(screen.getByRole('radio', { name: '水产养殖' })).toBeChecked()
})

it('结果未定时再打开：沿用当时选的类型核对（同一编号、同一内容）', async () => {
  mutate.mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_502', undefined, undefined, 502)).mockRejectedValueOnce(new AdminRequestError('ADMIN_HTTP_502', undefined, undefined, 502))
  render(<Harness />)
  fill()
  fireEvent.click(screen.getByRole('radio', { name: '锦鲤' }))
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '开通' })) })
  await screen.findByRole('button', { name: '再次核对' })
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  mutate.mockResolvedValueOnce({ ...opened, business_type: 'KOI' })
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '再打开' })) })
  expect(await screen.findByText('海丰水产 已开通')).toBeVisible()
  expect(mutate.mock.calls.at(-1)).toEqual(mutate.mock.calls[0])
  expect(mutate.mock.calls.at(-1)![2].business_type).toBe('KOI')
})
