import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { ScreenCameraPanel } from './ScreenCameraPanel'
import type { ScreenCameraPhoto, ScreenCameraSource, ScreenCameraView } from './types'

const UNITS = [{ unit_id: 'u1', name: '龙眼园' }, { unit_id: 'u2', name: '荔枝园' }]
const view = (id: string, name: string, latest: ScreenCameraView['latest'], extra: Partial<ScreenCameraView> = {}): ScreenCameraView =>
  ({ view_id: id, camera_no: 1, preset_no: null, name, active: true, latest, ...extra })
const photo = (index: number): ScreenCameraPhoto =>
  ({ photo_id: 'p' + index, captured_at: `2026-12-11T${String(index % 24).padStart(2, '0')}:05:00+08:00`, kind: 'DAY_ROUND', asset_id: 'full' + index, thumb_asset_id: 'thumb' + index })

function fakeSource(views: Record<string, ScreenCameraView[]>, pages: Record<string, { items: ScreenCameraPhoto[]; next_before: string | null }> = {}) {
  const source = {
    views: vi.fn(async (unitId: string) => views[unitId] ?? []),
    photos: vi.fn(async (_unit: string, _view: string, before: string | null) => pages[before ?? 'first'] ?? { items: [], next_before: null }),
    image: vi.fn(async (_unit: string, assetId: string) => 'blob:' + assetId),
  }
  return source as typeof source & ScreenCameraSource
}

beforeEach(() => { vi.useFakeTimers({ toFake: ['Date'], now: new Date('2026-12-20T02:00:00Z') }) }) // 不是今年的日期会带年份，别跟着真日历变
afterEach(() => { vi.useRealTimers() })
it('shows latest photo per view with time', async () => {
  const source = fakeSource({ u1: [
    view('v1', '东边全景', { photo_id: 'p1', captured_at: '2026-12-11T07:02:00+08:00', asset_id: 'a1', thumb_asset_id: 'h1' }, { camera_no: 4, preset_no: 2 }),
    view('v2', '西边全景', null),
  ] })
  render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u1" />)
  expect(await screen.findByRole('img', { name: '东边全景' })).toHaveAttribute('src', 'blob:h1')
  expect(screen.getByText('12-11 07:02')).toBeInTheDocument()
  expect(screen.getByText('西边全景')).toBeInTheDocument()
  expect(screen.getByText('还没有照片')).toBeInTheDocument()
  expect(screen.getByText('4号 预置位2')).toBeInTheDocument()
  expect(source.image.mock.calls.map(call => call[1])).toEqual(['h1'])
})

it('unit picker lists given units and defaults to initialUnitId', async () => {
  const source = fakeSource({ u1: [], u2: [view('v9', '荔枝全景', null)] })
  render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u2" />)
  const picker = screen.getByRole('combobox', { name: '地块' })
  expect(within(picker).getAllByRole('option').map(option => option.textContent)).toEqual(['龙眼园', '荔枝园'])
  expect(picker).toHaveValue('u2')
  expect(await screen.findByText('荔枝全景')).toBeInTheDocument()
  fireEvent.change(picker, { target: { value: 'u1' } })
  expect(await screen.findByText('这块地还没有摄像头照片')).toBeInTheDocument()
  expect(source.views.mock.calls.map(call => call[0])).toEqual(['u2', 'u1'])
})

it('opening a view shows history in the same panel and 返回 goes back', async () => {
  const first = Array.from({ length: 12 }, (_, index) => photo(index + 1))
  const source = fakeSource({ u1: [view('v1', '东边全景', { photo_id: 'p1', captured_at: first[0].captured_at, asset_id: 'full1', thumb_asset_id: 'thumb1' })] },
    { first: { items: first, next_before: 'cursor-1' }, 'cursor-1': { items: [photo(13)], next_before: null } })
  const { container } = render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u1" />)
  fireEvent.click(await screen.findByRole('button', { name: /东边全景/ }))
  expect(container.querySelector('dialog')).toBeNull()
  expect(await screen.findByRole('img', { name: /东边全景 12-11 01:05/ })).toHaveAttribute('src', 'blob:full1')
  await waitFor(() => expect(screen.getAllByRole('button', { name: /^12-11/ })).toHaveLength(12))
  expect(source.photos).toHaveBeenLastCalledWith('u1', 'v1', null, expect.any(AbortSignal))
  fireEvent.click(screen.getByRole('button', { name: '更早' }))
  await waitFor(() => expect(screen.getAllByRole('button', { name: /^12-11/ })).toHaveLength(13))
  expect(source.photos).toHaveBeenLastCalledWith('u1', 'v1', 'cursor-1', expect.any(AbortSignal))
  expect(screen.queryByRole('button', { name: '更早' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '返回' }))
  expect(await screen.findByRole('button', { name: /东边全景/ })).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '更早' })).not.toBeInTheDocument()
})

it('images load at most four at a time', async () => {
  const views = Array.from({ length: 13 }, (_, index) => view('v' + index, '视角' + index, { photo_id: 'p' + index, captured_at: '2026-12-11T07:00:00+08:00', asset_id: 'a' + index, thumb_asset_id: 'h' + index }))
  const source = fakeSource({ u1: views })
  let inFlight = 0, peak = 0
  const pending: Array<() => void> = []
  source.image.mockImplementation((_unit: string, assetId: string) => new Promise<string>(resolve => {
    inFlight += 1; peak = Math.max(peak, inFlight)
    pending.push(() => { inFlight -= 1; resolve('blob:' + assetId) })
  }))
  render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u1" />)
  await waitFor(() => expect(source.image).toHaveBeenCalledTimes(4))
  while (pending.length) { await act(async () => { pending.shift()!() }) }
  await waitFor(() => expect(screen.getAllByRole('img')).toHaveLength(13))
  expect(source.image).toHaveBeenCalledTimes(13)
  expect(peak).toBe(4)
})

it('revokes blob urls on unmount', async () => {
  const revoke = vi.fn()
  const original = URL.revokeObjectURL
  URL.revokeObjectURL = revoke
  const source = fakeSource({ u1: [
    view('v1', '东边全景', { photo_id: 'p1', captured_at: '2026-12-11T07:02:00+08:00', asset_id: 'a1', thumb_asset_id: 'h1' }),
    view('v2', '西边全景', { photo_id: 'p2', captured_at: '2026-12-11T07:03:00+08:00', asset_id: 'a2', thumb_asset_id: null }),
  ] })
  const { unmount } = render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u1" />)
  await waitFor(() => expect(screen.getAllByRole('img')).toHaveLength(2))
  unmount()
  expect(revoke.mock.calls.map(call => call[0]).sort()).toEqual(['blob:a2', 'blob:h1'])
  URL.revokeObjectURL = original
})

it('no edit controls', async () => {
  const source = fakeSource({ u1: [view('v1', '东边全景', { photo_id: 'p1', captured_at: '2026-12-11T07:02:00+08:00', asset_id: 'a1', thumb_asset_id: 'h1' })] })
  const { container } = render(<ScreenCameraPanel source={source} units={UNITS} initialUnitId="u1" />)
  await screen.findByRole('img', { name: '东边全景' })
  for (const word of ['登记', '修改', '拆除', '拍照计划']) expect(container.textContent).not.toContain(word)
})
