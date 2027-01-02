import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FieldCameras } from './FieldCameras'
import { FarmRequestError, type FarmClient } from '../api/farm'

const SECTION = {
  unit: { unit_id: 'u1', name: '龙眼园', station_id: 's1' }, can_edit: true,
  boxes: [{
    gateway_id: 'g1', name: '中间杆盒子', auth_status: 'ACTIVE',
    schedule: { capture_minutes: [420, 540, 660, 780, 900, 1020], ai_minutes: [660, 900], night_start: '19:00', night_end: '06:00', version: 1 },
    times: { online: true, supported: true },
    cameras: [
      { camera_id: 'c1', slot_no: 1, kind: 'BULLET', model: '示例枪机', lan_address: '192.168.50.101', status: 'ACTIVE', version: 1, last_photo_at: '2026-12-11T07:00:41+08:00', offline: false },
      { camera_id: 'c2', slot_no: 2, kind: 'BULLET', model: '示例枪机', lan_address: '192.168.50.102', status: 'ACTIVE', version: 1, last_photo_at: null, offline: true },
      { camera_id: 'c4', slot_no: 4, kind: 'PTZ', model: '示例球机', lan_address: '192.168.50.105', status: 'ACTIVE', version: 1, last_photo_at: '2026-12-11T07:02:00+08:00', offline: false },
    ],
    rounds_today: [
      { scheduled_at: '2026-12-11T07:00:00+08:00', ai_round: false, expected: 3, received: 2, state: 'PARTIAL', missing: [{ camera_no: 2, preset_no: null, reason: 'TIMEOUT' }] },
      { scheduled_at: '2026-12-11T09:00:00+08:00', ai_round: false, expected: 3, received: 0, state: 'NOT_RECEIVED', missing: [{ camera_no: 2, preset_no: null, reason: null }] },
    ],
  }],
  views: [{ view_id: 'v3', camera_id: 'c4', camera_no: 4, preset_no: 3, purpose: 'TREE', sample_tree_id: 't3', name: 'S03 特写', active: true, latest: { photo_id: 'p1', captured_at: '2026-12-11T07:02:00+08:00', asset_id: 'a1', thumb_asset_id: 'h1' } }],
  sample_trees: [{ tree_id: 't3', code: 'S03', name: '路边大树', note: '', location_asset_id: null, status: 'ACTIVE', version: 1 }],
}
const SEASON_KEY = 'GET /units/u1/camera-season?days=365'
type Call = { key: string; body?: Record<string, unknown> }
function mockClient(routes: Record<string, unknown>) {
  const calls: Call[] = []
  const request = vi.fn(async (path: string, method = 'GET', body?: Record<string, unknown>) => {
    const key = method + ' ' + path.replace('/organizations/org', '')
    calls.push({ key, body })
    if (key === SEASON_KEY && !(key in routes)) throw new FarmRequestError('SCOPE_FORBIDDEN', '没有权限', 403)
    if (key in routes) { const value = routes[key]; return typeof value === 'function' ? value() : value }
    throw new Error('unexpected ' + key)
  })
  const mediaUrl = vi.fn(async (_company: string, asset: string) => 'blob:' + asset)
  return { calls, mediaUrl, client: { request, mediaUrl, organizationPath: (company: string, path: string) => '/organizations/' + company + path } as unknown as FarmClient }
}

it('显示轮次状态和照片墙，没有编辑权限时不显示登记', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  expect(await screen.findByRole('button', { name: /09:00 没收到/ })).toBeInTheDocument()
  expect(within(screen.getByRole('row', { name: /2号/ })).getByText('掉线')).toBeInTheDocument()
  expect(await screen.findByRole('img', { name: 'S03 特写' })).toHaveAttribute('src', 'blob:h1')
  expect(m.mediaUrl.mock.calls.map(call => call[1])).toEqual(['h1'])
  expect(screen.queryByRole('button', { name: '登记相机' })).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /^删除/ })).not.toBeInTheDocument()
})

it('相机列表每行直接能删除，问一次再删', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'PUT /units/u1/cameras/c2': {} })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('button', { name: '删除2号相机' }))
  const dialog = within(await screen.findByRole('alertdialog', { name: '删除2号枪机？' }))
  expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(false)
  fireEvent.click(dialog.getByRole('button', { name: '删除' }))
  await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
  expect(m.calls.find(call => call.key.startsWith('PUT '))!.body).toMatchObject({ expected_version: 1, status: 'REMOVED', lan_address: '192.168.50.102' })
})

it('改拍照计划带上版本号', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'PUT /units/u1/camera-boxes/g1/schedule': { ...SECTION.boxes[0].schedule, version: 2 } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  fireEvent.change(screen.getByLabelText('其他时间'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '添加' }))
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(true))
  const put = m.calls.find(call => call.key === 'PUT /units/u1/camera-boxes/g1/schedule')!
  expect(put.body).toMatchObject({ expected_version: 1, capture_minutes: [300, 420, 540, 660, 780, 900, 1020], ai_minutes: [660, 900], night_start: '19:00', night_end: '06:00' })
  expect(put.body!.client_command_id).toEqual(expect.any(String))
})

it('schedule form accepts more than 12 hours', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'PUT /units/u1/camera-boxes/g1/schedule': { ...SECTION.boxes[0].schedule, version: 2 } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  for (const hour of [0, 1, 2, 3, 4, 5, 6, 8, 10, 12, 14, 16, 18]) {
    fireEvent.change(screen.getByLabelText('其他时间'), { target: { value: String(hour) } })
    fireEvent.click(screen.getByRole('button', { name: '添加' }))
  }
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(true))
  const put = m.calls.find(call => call.key === 'PUT /units/u1/camera-boxes/g1/schedule')!
  expect(put.body!.capture_minutes).toHaveLength(19)
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('schedule form asks for at least one time when none is picked', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  const hours = within(screen.getByRole('group', { name: '几点拍' }))
  for (const hour of [7, 9, 11, 13, 15, 17]) fireEvent.click(hours.getByRole('button', { name: hour + '点' }))
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('至少选一个拍照时间')
  expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(false)
})

it('round label shows 没拍到 when every missing view has a reason', async () => {
  const box = { ...SECTION.boxes[0], rounds_today: [
    ...SECTION.boxes[0].rounds_today,
    { scheduled_at: '2026-12-11T11:00:00+08:00', ai_round: true, expected: 3, received: 0, state: 'NOT_RECEIVED', missing: [{ camera_no: 1, preset_no: null, reason: 'UNREACHABLE' }, { camera_no: 4, preset_no: 3, reason: 'TIMEOUT' }] },
    { scheduled_at: '2026-12-11T13:00:00+08:00', ai_round: false, expected: 3, received: 0, state: 'NOT_RECEIVED', missing: [{ camera_no: 1, preset_no: null, reason: 'UNREACHABLE' }, { camera_no: 2, preset_no: null, reason: null }] },
  ] }
  const m = mockClient({ 'GET /units/u1/cameras': { ...SECTION, boxes: [box] } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  expect(await screen.findByRole('button', { name: /11:00 没拍到/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /13:00 没收到/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /09:00 没收到/ })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: /07:00 部分 2\/3/ })).toBeInTheDocument()
})

it('保存时断网，再点保存沿用同一个操作编号', async () => {
  let tries = 0
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'POST /units/u1/camera-views': () => { if (!tries++) throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络连接失败'); return SECTION.views[0] } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '视角' }))
  fireEvent.click(screen.getByRole('button', { name: '修改' }))
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('网络连接失败')
  fireEvent.click(screen.getByRole('button', { name: '保存' }))
  expect(await screen.findByText('已保存。')).toBeInTheDocument()
  const ids = m.calls.filter(call => call.key.startsWith('POST ')).map(call => call.body!.client_command_id)
  expect(ids).toHaveLength(2)
  expect(ids[1]).toBe(ids[0])
})

it('照片墙 13 张图同时在取的不超过 4 张，最后都取到', async () => {
  const views = Array.from({ length: 13 }, (_, index) => ({ ...SECTION.views[0], view_id: 'w' + index, preset_no: index + 1, name: '视角' + index, latest: { ...SECTION.views[0].latest, asset_id: 'a' + index, thumb_asset_id: 'h' + index } }))
  const m = mockClient({ 'GET /units/u1/cameras': { ...SECTION, views } })
  let active = 0, most = 0
  m.mediaUrl.mockImplementation(async (_company: string, asset: string) => {
    most = Math.max(most, ++active)
    await new Promise(resolve => setTimeout(resolve, 5))
    active--
    return 'blob:' + asset
  })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  await waitFor(() => expect(screen.getAllByRole('img')).toHaveLength(13))
  expect(most).toBe(4)
})

const PTZ_VIEW = { ...SECTION.views[0], ptz_adjust: 'READY', ptz_occupied_by: null, adjusted_at: null }

it('ptz_adjust=OFFLINE 时按钮灰掉并写“盒子离线”；UNSUPPORTED 写“盒子程序还不支持调整”；OCCUPIED 写“<ptz_occupied_by>正在调整”', async () => {
  const cases: [string, string | null, string][] = [['OFFLINE', null, '盒子离线'], ['UNSUPPORTED', null, '盒子程序还不支持调整'], ['OCCUPIED', '示例员工', '示例员工正在调整']]
  for (const [state, by, text] of cases) {
    const m = mockClient({ 'GET /units/u1/cameras': { ...SECTION, views: [{ ...PTZ_VIEW, ptz_adjust: state, ptz_occupied_by: by }] } })
    const { unmount } = render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
    expect(await screen.findByRole('button', { name: '调整' })).toBeDisabled()
    expect(screen.getByText(text)).toBeInTheDocument()
    unmount()
  }
})

it('视角列表里调整过的视角显示“方向最后调整：12-20 14:05”', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': { ...SECTION, views: [{ ...PTZ_VIEW, adjusted_at: '2026-12-20T14:05:30+08:00' }] } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '视角' }))
  expect(screen.getByText(/方向最后调整：(\d{4}-)?12-20 14:05$/)).toBeInTheDocument()
})

it('照片历史里在调整后的第一张照片前插“方向调整 12-20 14:05”（调整后又改了名也算），点开看到调整人和前后位置', async () => {
  const photo = (id: string, view: string, at: string) => ({ photo_id: id, view_id: view, captured_at: at, kind: 'DAY_ROUND', asset_id: 'a' + id, thumb_asset_id: null })
  // v3b 是存预置位加的版本，v3c 是之后改名加的版本（没拍到 v3b 的照片）
  const m = mockClient({
    'GET /units/u1/cameras': { ...SECTION, views: [{ ...PTZ_VIEW, view_id: 'v3c' }] },
    'GET /units/u1/camera-photos?camera_id=c4&limit=20&preset_no=3': {
      items: [photo('p3', 'v3c', '2026-12-20T15:00:00+08:00'), photo('p2', 'v3', '2026-12-20T13:00:00+08:00'), photo('p1', 'v3', '2026-12-20T11:00:00+08:00')],
      next_before: null,
      adjustments: [{ view_id: 'v3b', view_ids: ['v3b', 'v3c'], adjusted_at: '2026-12-20T14:05:00+08:00', adjusted_by: '示例管理员', position: { pan_deg: 120, tilt_deg: 5, zoom: 2 }, before: { pan_deg: 119, tilt_deg: 0, zoom: 1 } }],
    },
  })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  fireEvent.click(await screen.findByRole('button', { name: /S03 特写/ }))
  const mark = await screen.findByRole('button', { name: /方向调整 (\d{4}-)?12-20 14:05/ })
  const tiles = screen.getAllByRole('button', { name: /12-20 1[135]:00/ })
  expect(tiles).toHaveLength(3)
  expect(tiles[0].compareDocumentPosition(mark) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  expect(mark.compareDocumentPosition(tiles[1]) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  fireEvent.click(mark)
  expect(screen.getByText('示例管理员')).toBeInTheDocument()
  expect(screen.getByText('水平 119° 俯仰 0° 变倍 1')).toBeInTheDocument()
  expect(screen.getByText('水平 120° 俯仰 5° 变倍 2')).toBeInTheDocument()
})

const PHOTO_KEY = 'GET /units/u1/camera-photos?camera_id=c4&limit=20&preset_no=3'
const AI_RESULT = { usable: true, unusable_reason: null, phenology: 'GREEN_FRUIT', flower: null, fruit: 'MEDIUM', leaf_drop: { level: 'NONE', where: '' }, dieback: { level: 'NONE', where: '' }, fruit_drop: { level: 'NONE', where: '' }, wind_damage: { level: 'NONE', where: '' }, diseases: [], summary: '' }
const listPhoto = { photo_id: 'p1', view_id: 'v3', captured_at: '2026-12-11T07:02:00+08:00', kind: 'DAY_ROUND', asset_id: 'a1', thumb_asset_id: 'h1' }

it('刚打开的大图也有结论', async () => {
  const ai = { state: 'DONE', reason: null, final: 'SCREEN', review: null, passes: [{ role: 'SCREEN', status: 'SUCCEEDED', error_code: null, model: 'qwen3.8-flash', created_at: '2026-12-11T07:10:00+08:00', result: AI_RESULT }] }
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, [PHOTO_KEY]: { items: [{ ...listPhoto, ai }], next_before: null } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  fireEvent.click(await screen.findByRole('button', { name: /S03 特写/ }))
  const conclusion = await screen.findByRole('region', { name: 'AI 分析' })
  expect(conclusion).toHaveTextContent('青果')
})

it('换一张照片，结论跟着换', async () => {
  const ai = (phenology: string) => ({ state: 'DONE', reason: null, final: 'SCREEN', review: null, passes: [{ role: 'SCREEN', status: 'SUCCEEDED', error_code: null, model: 'qwen3.8-flash', created_at: '2026-12-11T07:10:00+08:00', result: { ...AI_RESULT, phenology } }] })
  const older = { ...listPhoto, photo_id: 'p0', asset_id: 'a0', thumb_asset_id: 'h0', captured_at: '2026-12-10T11:00:00+08:00' }
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, [PHOTO_KEY]: { items: [{ ...listPhoto, ai: ai('GREEN_FRUIT') }, { ...older, ai: ai('COLORING') }], next_before: null } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  fireEvent.click(await screen.findByRole('button', { name: /S03 特写/ }))
  expect(await screen.findByRole('region', { name: 'AI 分析' })).toHaveTextContent('青果')
  fireEvent.click(screen.getByRole('button', { name: /12-10 11:00$/ }))
  expect(screen.getByRole('region', { name: 'AI 分析' })).toHaveTextContent('转色成熟')
  expect(screen.getByRole('region', { name: 'AI 分析' })).not.toHaveTextContent('青果')
})

it('历史照片一页一页翻，能跳到某一天：从那天最后一张读起，大图跟着换', async () => {
  const older = { ...listPhoto, photo_id: 'p0', asset_id: 'a0', thumb_asset_id: 'h0', captured_at: '2026-12-10T11:00:00+08:00' }
  const target = { ...listPhoto, photo_id: 'p9', asset_id: 'a9', thumb_asset_id: 'h9', captured_at: '2026-11-05T17:00:00+08:00' }
  const from = (before: string) => 'GET /units/u1/camera-photos?' + new URLSearchParams({ camera_id: 'c4', limit: '20', preset_no: '3', before })
  const m = mockClient({
    'GET /units/u1/cameras': SECTION, [PHOTO_KEY]: { items: [listPhoto], next_before: 'n1' }, [from('n1')]: { items: [older], next_before: null },
    [from('2026-11-06T00:00:00+08:00|00000000-0000-0000-0000-000000000000')]: { items: [target], next_before: null },
  })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  fireEvent.click(await screen.findByRole('button', { name: /S03 特写/ }))
  const dialog = within(await screen.findByRole('dialog'))
  await dialog.findByRole('button', { name: /12-11 07:02$/ })
  fireEvent.click(dialog.getByRole('button', { name: '下一页' }))
  expect(await dialog.findByRole('button', { name: /12-10 11:00$/ })).toBeInTheDocument()
  expect(dialog.queryByRole('button', { name: /12-11 07:02$/ })).toBeNull()
  fireEvent.change(dialog.getByLabelText('跳到某一天'), { target: { value: '2026-11-05' } })
  expect(await dialog.findByRole('button', { name: /11-05 17:00$/, pressed: true })).toBeInTheDocument()
  fireEvent.click(dialog.getByRole('button', { name: '回到最新' }))
  expect(await dialog.findByRole('button', { name: /12-11 07:02$/, pressed: true })).toBeInTheDocument()
})

it('没有权限时不显示整季变化；读取失败时可以重试，不挡照片墙', async () => {
  const denied = mockClient({ 'GET /units/u1/cameras': SECTION })
  const first = render(<FieldCameras client={denied.client} company="org" unitId="u1" canEdit={false} />)
  await waitFor(() => expect(denied.calls.some(call => call.key === SEASON_KEY)).toBe(true))
  await waitFor(() => expect(screen.queryByRole('region', { name: '整季变化' })).not.toBeInTheDocument())
  first.unmount()
  const broken = mockClient({ 'GET /units/u1/cameras': SECTION, [SEASON_KEY]: () => { throw new FarmRequestError('NETWORK_UNAVAILABLE', '网络连接失败') } })
  render(<FieldCameras client={broken.client} company="org" unitId="u1" canEdit={false} />)
  expect(await within(await screen.findByRole('region', { name: '整季变化' })).findByRole('button', { name: /重试/ })).toBeInTheDocument()
  expect(await screen.findByRole('img', { name: 'S03 特写' })).toBeInTheDocument()
})

it('不在 AI 轮次里的照片没有 AI 分析', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, [PHOTO_KEY]: { items: [{ ...listPhoto, ai: null }], next_before: null } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit={false} />)
  fireEvent.click(await screen.findByRole('button', { name: /S03 特写/ }))
  expect(await screen.findByRole('button', { name: /12-11 07:02$/, pressed: true })).toBeInTheDocument()
  expect(screen.queryByText('AI 分析')).not.toBeInTheDocument()
})

it('加 8:15 这样的时间；离得太近时说明是哪两个', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'PUT /units/u1/camera-boxes/g1/schedule': { ...SECTION.boxes[0].schedule, version: 2 } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  const pick = (value: string) => { const [hour, minute] = value.split(':').map(Number); fireEvent.change(screen.getByLabelText('其他时间'), { target: { value: String(hour) } }); fireEvent.change(screen.getByLabelText('分钟'), { target: { value: String(minute) } }) }
  const add = (value: string) => { pick(value); fireEvent.click(screen.getByRole('button', { name: '添加' })) }
  fireEvent.click(screen.getByRole('button', { name: '添加' }))
  expect(screen.getByRole('alert')).toHaveTextContent('请先选几点。')
  pick('08:20')
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(screen.getAllByRole('alert').at(-1)).toHaveTextContent('08:20 还没添加，请先点“添加”。'))
  add('09:05')
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('09:00 和 09:05 离得太近，至少隔 10 分钟。'))
  const times = within(screen.getByRole('group', { name: '几点拍' }))
  fireEvent.click(times.getByRole('button', { name: '09:05' }))
  add('08:15')
  fireEvent.click(within(screen.getByRole('group', { name: '交给 AI 的轮次' })).getByRole('button', { name: '08:15' }))
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(true))
  expect(m.calls.find(call => call.key.startsWith('PUT '))!.body).toMatchObject({ capture_minutes: [420, 495, 540, 660, 780, 900, 1020], ai_minutes: [495, 660, 900] })
})

it('时间块右上角的 × 把它从计划里删掉，能再加回来', async () => {
  const m = mockClient({ 'GET /units/u1/cameras': SECTION, 'PUT /units/u1/camera-boxes/g1/schedule': { ...SECTION.boxes[0].schedule, version: 2 } })
  render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  const times = within(screen.getByRole('group', { name: '几点拍' }))
  expect(times.queryByRole('button', { name: '8点' })).toBeNull()
  for (const name of ['删除 7点', '删除 11点']) fireEvent.click(times.getByRole('button', { name }))
  expect(times.queryByRole('button', { name: '11点' })).toBeNull()
  fireEvent.change(screen.getByLabelText('其他时间'), { target: { value: '7' } })
  fireEvent.click(screen.getByRole('button', { name: '添加' }))
  expect(times.getByRole('button', { name: '7点', pressed: true })).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(true))
  expect(m.calls.find(call => call.key.startsWith('PUT '))!.body).toMatchObject({ capture_minutes: [420, 540, 780, 900, 1020], ai_minutes: [900] })
})

it('日出、日落自动拍：显示今天的时刻，离手动时间太近时说明，可以一个手动时间都不留', async () => {
  const box = { ...SECTION.boxes[0], schedule: { ...SECTION.boxes[0].schedule, capture_minutes: [435], ai_minutes: [], at_sunrise: false, at_sunset: false }, sun: { sunrise: 440, sunset: 1085 } }
  const m = mockClient({ 'GET /units/u1/cameras': { ...SECTION, boxes: [box] }, 'PUT /units/u1/camera-boxes/g1/schedule': { ...box.schedule, version: 2 } })
  const page = render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  const auto = within(screen.getByRole('group', { name: '每天自动' }))
  fireEvent.click(auto.getByRole('button', { name: '日出 07:20' }))
  fireEvent.click(auto.getByRole('button', { name: '日落 18:05' }))
  expect(auto.getByText('今天日出和 07:15 离得太近，只拍 07:15')).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '删除 07:15' }))
  expect(auto.queryByText(/离得太近/)).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '保存计划' }))
  await waitFor(() => expect(m.calls.some(call => call.key.startsWith('PUT '))).toBe(true))
  expect(m.calls.find(call => call.key.startsWith('PUT '))!.body).toMatchObject({ capture_minutes: [], at_sunrise: true, at_sunset: true })
  page.unmount()
  const nowhere = mockClient({ 'GET /units/u1/cameras': { ...SECTION, boxes: [{ ...box, sun: null }] } })
  render(<FieldCameras client={nowhere.client} company="org" unitId="u1" canEdit />)
  fireEvent.click(await screen.findByRole('tab', { name: '拍照计划' }))
  expect(screen.getByRole('button', { name: '日出' })).toBeDisabled()
})

it('马上拍一次：通知盒子，拍完显示结果；盒子程序旧时不能点', async () => {
  const at = '2026-12-11T10:12:00+08:00'
  const section = (state: string) => ({ ...SECTION, boxes: [{ ...SECTION.boxes[0], rounds_today: [{ scheduled_at: at, ai_round: false, expected: 3, received: state === 'COMPLETE' ? 3 : 0, state, missing: [] }] }] })
  let state = 'WAITING'
  const m = mockClient({ 'GET /units/u1/cameras': () => section(state), 'PUT /units/u1/camera-boxes/g1/schedule': { scheduled_at: at } })
  const page = render(<FieldCameras client={m.client} company="org" unitId="u1" canEdit />)
  const button = await screen.findByRole('button', { name: '马上拍一次' })
  fireEvent.click(button)
  expect(await screen.findByText('已通知盒子，约 1 分钟内开始拍')).toBeInTheDocument()
  expect(button).toBeDisabled()
  expect(m.calls.find(call => call.key.startsWith('PUT '))!.body).toEqual({ client_command_id: expect.any(String), capture_now: true })
  state = 'COMPLETE'
  fireEvent.click(screen.getByRole('button', { name: '刷新' }))
  expect(await screen.findByText('10:12 这次收齐')).toBeInTheDocument()
  page.unmount()
  const old = mockClient({ 'GET /units/u1/cameras': { ...SECTION, boxes: [{ ...SECTION.boxes[0], times: { online: true, supported: false } }] } })
  render(<FieldCameras client={old.client} company="org" unitId="u1" canEdit />)
  expect(await screen.findByRole('button', { name: '马上拍一次' })).toBeDisabled()
  fireEvent.click(screen.getByRole('tab', { name: '拍照计划' }))
  expect(screen.queryByLabelText('分钟')).not.toBeInTheDocument()
})
