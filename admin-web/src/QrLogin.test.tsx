import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import QrLogin from './QrLogin'
import type { QrChallenge, QrLoginClient, QrPoll } from './api/qrLogin'

const challenge = (id = 'c1'): QrChallenge => ({ challenge_id: id, expires_at: new Date(Date.now() + 120_000).toISOString(), poll_after_ms: 1500, qr: { kind: 'text', text: 'HUAHAI-LOGIN:AB12CD34' } })
const flush = async (ms = 0) => { await act(async () => { await vi.advanceTimersByTimeAsync(ms) }) }
function setup(polls: Array<QrPoll | Error>) {
  const queue = [...polls]
  const client: QrLoginClient = { create: vi.fn(async () => challenge(`c${(client.create as ReturnType<typeof vi.fn>).mock.calls.length}`)), poll: vi.fn(async () => { const n = queue.shift() ?? { status: 'PENDING' as const }; if (n instanceof Error) throw n; return n }) }
  const done = vi.fn(), sms = vi.fn(), pwd = vi.fn()
  render(<QrLogin client={client} onDone={done} onSms={sms} onPassword={pwd} />)
  return { client, done, sms, pwd }
}
beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

it('默认显示二维码与倒计时', async () => {
  setup([])
  await flush(0)
  expect(screen.getByAltText('登录二维码')).toBeInTheDocument()
  expect(screen.getByText('2:00')).toBeInTheDocument()
  await flush(10_000)
  expect(screen.getByText('1:50')).toBeInTheDocument()
})
it('轮询到已扫码显示姓名，到 AUTHENTICATED 调 onDone', async () => {
  const user = { displayName: '示例负责人', roles: ['ORG_ADMIN'] }
  const { done, client } = setup([{ status: 'PENDING' }, { status: 'SCANNED', display_name: '示例负责人' }, { status: 'AUTHENTICATED', user }])
  await flush(1500); await flush(1500)
  expect(screen.getByText(/已扫码（示例负责人），请在手机上确认/)).toBeInTheDocument()
  await flush(1500)
  expect(done).toHaveBeenCalledWith(user)
  const calls = (client.poll as ReturnType<typeof vi.fn>).mock.calls.length
  await flush(10_000)
  expect((client.poll as ReturnType<typeof vi.fn>).mock.calls.length).toBe(calls)
})
it('过期显示刷新，点了重新创建', async () => {
  const { client } = setup([{ status: 'EXPIRED' }])
  await flush(1500)
  expect(screen.getByText('二维码已过期')).toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '刷新' })) })
  await flush(0)
  expect(client.create).toHaveBeenCalledTimes(2)
  expect(screen.getByAltText('登录二维码')).toBeInTheDocument()
})
it('手机上取消显示已取消，可重新扫码', async () => {
  const { client } = setup([{ status: 'CANCELLED' }])
  await flush(1500)
  expect(screen.getByText('已取消')).toBeInTheDocument()
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重新扫码' })) })
  expect(client.create).toHaveBeenCalledTimes(2)
})
it('网络错误显示原因并可重试', async () => {
  const { client } = setup([new Error('Failed to fetch'), new Error('Failed to fetch')])
  await flush(1500)
  expect(screen.queryByRole('alert')).toBeNull()
  await flush(1500)
  expect(screen.getByRole('alert')).toHaveTextContent('请检查网络后重试')
  await act(async () => { fireEvent.click(screen.getByRole('button', { name: '重试' })) })
  expect(client.create).toHaveBeenCalledTimes(2)
})
it('页面隐藏时不轮询，显示后立即补查；卸载后不再轮询', async () => {
  const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(true)
  const { client } = setup([])
  await flush(6000)
  expect(client.poll).not.toHaveBeenCalled()
  hidden.mockReturnValue(false)
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')) })
  await flush(0)
  expect(client.poll).toHaveBeenCalledTimes(1)
  hidden.mockRestore()
})
it('卸载清理定时器', async () => {
  const queue: QrPoll[] = []
  const client: QrLoginClient = { create: vi.fn(async () => challenge()), poll: vi.fn(async () => queue.shift() ?? { status: 'PENDING' as const }) }
  const { unmount } = render(<QrLogin client={client} onDone={vi.fn()} onPassword={vi.fn()} />)
  await flush(1500)
  unmount()
  const n = (client.poll as ReturnType<typeof vi.fn>).mock.calls.length
  await flush(10_000)
  expect((client.poll as ReturnType<typeof vi.fn>).mock.calls.length).toBe(n)
})
it('两个切换按钮可进入短信 / 密码登录，页面不出现禁用词', async () => {
  const { sms, pwd } = setup([])
  await flush(0)
  fireEvent.click(screen.getByRole('button', { name: '短信验证码登录' }))
  fireEvent.click(screen.getByRole('button', { name: '账号密码登录' }))
  expect(sms).toHaveBeenCalled(); expect(pwd).toHaveBeenCalled()
  expect(document.body.textContent).not.toMatch(/后台账号|最高负责人|IAM|编号|验证器/)
})
