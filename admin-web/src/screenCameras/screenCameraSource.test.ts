import { afterEach, expect, it, vi } from 'vitest'
import { screenCameraSource } from './screenCameraSource'
const http = vi.hoisted(() => ({ request: vi.fn(), blob: vi.fn() }))
vi.mock('../api/http', () => ({ request: http.request, requestScreenCameraBlob: http.blob, AdminRequestError: class extends Error { constructor(readonly reasonCode: string) { super(reasonCode) } } }))
const base = '30000000-0000-4000-8000-000000000001', unit = 'd0000000-0000-4000-8000-000000000001', view = 'e0000000-0000-4000-8000-000000000001', asset = 'f0000000-0000-4000-8000-000000000001'
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); http.request.mockReset(); http.blob.mockReset() })

it('reads views and photo pages from the screen routes', async () => {
  const source = screenCameraSource(base), signal = new AbortController().signal
  http.request.mockResolvedValueOnce({ views: [{ view_id: view }] }).mockResolvedValueOnce({ items: [], next_before: 'c1' })
  expect(await source.views(unit, signal)).toEqual([{ view_id: view }])
  expect(await source.photos(unit, view, 'c0', signal)).toEqual({ items: [], next_before: 'c1' })
  expect(http.request.mock.calls.map(call => call[0])).toEqual([`/screens/${base}/ponds/${unit}/cameras`, `/screens/${base}/ponds/${unit}/cameras/${view}/photos?limit=12&before=c0`])
})

it('waits and retries an image when rate limited, then returns a blob URL', async () => {
  vi.useFakeTimers()
  vi.stubGlobal('URL', Object.assign(class extends URL {}, { createObjectURL: () => 'blob:photo' }))
  http.blob.mockRejectedValueOnce(Object.assign(new Error('limited'), { status: 429 }))
    .mockResolvedValueOnce({ blob: new Blob(['x']), headers: new Headers({ 'X-Asset-Id': asset }) })
  const url = screenCameraSource(base).image(unit, asset, new AbortController().signal)
  await vi.advanceTimersByTimeAsync(1000)
  expect(await url).toBe('blob:photo')
  expect(http.blob).toHaveBeenCalledTimes(2)
  expect(http.blob.mock.calls[0][0]).toBe(`/screens/${base}/ponds/${unit}/camera-assets/${asset}`)
})
