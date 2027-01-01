import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../api/farm'
import { cameraApi, type CameraBox, type CameraView, type PtzCommand } from './api'
import { PtzPanel } from './PtzPanel'

const VIEW = { view_id: 'v2', camera_id: 'c3', camera_no: 3, preset_no: 2, purpose: 'PANORAMA', sample_tree_id: null, name: '球机预置位2', active: true, latest: null, ptz_adjust: 'READY', ptz_occupied_by: null, adjusted_at: null } as CameraView
const BOX = { gateway_id: 'g1', name: '示例果园盒子', auth_status: 'ACTIVE', schedule: { capture_minutes: [420, 540, 660, 780, 900, 1020], ai_minutes: [], night_start: '19:00', night_end: '06:00', version: 1 }, cameras: [], rounds_today: [] } as CameraBox
const PREVIEW = { asset_id: 'pv1', captured_at: '2026-12-20T12:31:05+08:00' }
const reply = (body: Record<string, unknown>, status: PtzCommand['status'], extra: Partial<PtzCommand> = {}): PtzCommand =>
  ({ request_id: String(body.client_command_id), action: body.action as PtzCommand['action'], status, error_code: null, position: null, preview: null, expires_at: '2026-12-20T12:32:00+08:00', ...extra })

/** post：收到指令时回什么；result：查结果时回什么（默认成功，GOTO/STEP 带预览图）。 */
function setup({ post, result }: { post?: (body: Record<string, unknown>) => unknown; result?: (body: Record<string, unknown>) => PtzCommand } = {}) {
  const posts: Record<string, unknown>[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    if (method === 'POST' && path.endsWith('/units/u1/camera-ptz')) { posts.push(body!); return post ? post(body!) : reply(body!, 'SENT') }
    const id = path.match(/\/camera-ptz\/([^/]+)$/)?.[1]
    const sent = posts.find(item => item.client_command_id === id)
    if (method === 'GET' && sent) return result ? result(sent) : reply(sent, 'OK', { preview: ['GOTO', 'STEP'].includes(String(sent.action)) ? PREVIEW : null })
    throw new Error('unexpected ' + method + ' ' + path)
  })
  const client = { request, mediaUrl: vi.fn(async (_company: string, asset: string) => 'blob:' + asset), organizationPath: (company: string, value: string) => '/organizations/' + company + value } as unknown as FarmClient
  const onClose = vi.fn(), onSaved = vi.fn()
  const view = render(<PtzPanel api={cameraApi(client, 'org', 'u1')} view={VIEW} box={BOX} onClose={onClose} onSaved={onSaved} pollMs={1} />)
  return { posts, onClose, onSaved, unmount: view.unmount }
}
const KEYS = ['上', '下', '左', '右', '拉近', '拉远', '回到预置位', '存为预置位 2']

afterEach(() => vi.useRealTimers())

it('打开面板先发 GOTO，回来后显示预览和“12:31 拍”', async () => {
  const { posts } = setup()
  expect(await screen.findByRole('img', { name: '球机预置位2 预览' })).toHaveAttribute('src', 'blob:pv1')
  expect(screen.getByText('12:31 拍')).toBeInTheDocument()
  expect(posts).toHaveLength(1)
  expect(posts[0]).toMatchObject({ camera_id: 'c3', preset_no: 2, action: 'GOTO', direction: null, step: null, client_command_id: expect.any(String) })
})

it('等结果时方向键都是灰的，显示“球机转动中，约 10 秒…”', async () => {
  setup({ post: () => new Promise(() => {}) })
  expect(await screen.findByText('球机转动中，约 10 秒…')).toBeInTheDocument()
  for (const name of KEYS) expect(screen.getByRole('button', { name })).toBeDisabled()
})

it('点“左”默认发 STEP LEFT LARGE；切到“小”后发 SMALL', async () => {
  const { posts } = setup()
  await screen.findByText('12:31 拍')
  fireEvent.click(screen.getByRole('button', { name: '左' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '左' })).toBeEnabled())
  fireEvent.click(screen.getByRole('radio', { name: '小' }))
  fireEvent.click(screen.getByRole('button', { name: '左' }))
  await waitFor(() => expect(posts).toHaveLength(3))
  expect(posts[1]).toMatchObject({ action: 'STEP', direction: 'LEFT', step: 'LARGE' })
  expect(posts[2]).toMatchObject({ action: 'STEP', direction: 'LEFT', step: 'SMALL' })
  expect(new Set(posts.map(item => item.client_command_id)).size).toBe(3)
})

it('“存为预置位 2”成功后提示已保存并刷新区块', async () => {
  const { posts, onSaved } = setup()
  await screen.findByText('12:31 拍')
  fireEvent.click(screen.getByRole('button', { name: '存为预置位 2' }))
  expect(await screen.findByText('已保存。')).toBeInTheDocument()
  expect(posts[1]).toMatchObject({ action: 'SAVE', preset_no: 2, direction: null, step: null })
  expect(onSaved).toHaveBeenCalledTimes(1)
})

it('关闭面板发 END', async () => {
  const { posts, onClose } = setup()
  await screen.findByText('12:31 拍')
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  expect(onClose).toHaveBeenCalled()
  await waitFor(() => expect(posts.map(item => item.action)).toEqual(['GOTO', 'END']))
})

it('这台盒子的拍照时间 10 分钟内就到时，面板写“HH:MM 要拍照，没存的挪动会被冲掉”', async () => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date('2026-12-20T12:52:00+08:00'))
  setup()
  expect(await screen.findByText('13:00 要拍照，没存的挪动会被冲掉')).toBeInTheDocument()
})

it('回报 BUSY_ROUND 显示“正在拍照，过几分钟再试”', async () => {
  setup({ result: body => reply(body, 'FAILED', { error_code: 'BUSY_ROUND' }) })
  expect(await screen.findByText('正在拍照，过几分钟再试')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '左' })).toBeEnabled()
})

it('卸载面板（换地块）也发 END', async () => {
  const { posts, unmount } = setup()
  await screen.findByText('12:31 拍')
  unmount()
  await waitFor(() => expect(posts.map(item => item.action)).toEqual(['GOTO', 'END']))
})

it('查了 45 次还是 SENT、但没过有效期后 10 秒，就接着等', async () => {
  let polls = 0
  const later = new Date(Date.now() + 60_000).toISOString()
  setup({ result: body => polls++ < 50 ? reply(body, 'SENT', { expires_at: later }) : reply(body, 'OK', { preview: PREVIEW }) })
  expect(await screen.findByText('12:31 拍')).toBeInTheDocument()
  expect(screen.queryByText('没等到球机回话，请再试一次')).not.toBeInTheDocument()
})

it('存预置位没回来就关了面板，存好后照样刷新区块', async () => {
  let savePolls = 0
  const { posts, onSaved } = setup({ result: body => body.action === 'SAVE' && savePolls++ < 5 ? reply(body, 'SENT') : reply(body, 'OK', { preview: body.action === 'GOTO' ? PREVIEW : null }) })
  await screen.findByText('12:31 拍')
  fireEvent.click(screen.getByRole('button', { name: '存为预置位 2' }))
  fireEvent.click(screen.getByRole('button', { name: '关闭' }))
  await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(1))
  await waitFor(() => expect(posts.map(item => item.action)).toEqual(['GOTO', 'SAVE', 'END']))
})
