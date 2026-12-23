import { describe, expect, it, vi } from 'vitest'
import type { FarmClient } from './api/farm'
import { dayParams, farmPage } from './farmList'

const NOON = Date.parse('2026-12-23T12:00:00+08:00')

describe('农事接口按页码取', () => {
  it('搜索、筛选、排序、页码拼成参数，没选的不带', () => {
    const request = vi.fn((..._input: unknown[]) => Promise.resolve({ items: [], total: 0 })), signal = new AbortController().signal
    void farmPage({ request } as unknown as FarmClient, '/organizations/a/batches?unit_id=u1')({
      q: '虾', filters: { status: 'ACTIVE', station_id: '', time: '2026-12-01~2026-12-20' }, sort: { key: 'start_date', dir: 'desc' }, limit: 20, offset: 40, signal,
    })
    const url = new URL(String(request.mock.calls[0][0]), 'http://x')
    expect(url.pathname).toBe('/organizations/a/batches')
    expect(Object.fromEntries(url.searchParams)).toEqual({ unit_id: 'u1', limit: '20', offset: '40', q: '虾', sort: '-start_date', status: 'ACTIVE', date_from: '2026-12-01', date_to: '2026-12-20' })
  })

  it('日期按北京时间算，两头都含', () => {
    expect(dayParams('today', NOON)).toEqual({ date_from: '2026-12-23' })
    expect(dayParams('7d', NOON)).toEqual({ date_from: '2026-12-17' })
    expect(dayParams('~2026-12-20', NOON)).toEqual({ date_to: '2026-12-20' })
    expect(dayParams('', NOON)).toEqual({})
  })
})
