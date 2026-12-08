import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi, type MockInstance } from 'vitest'
import { FIELD_POLL_MS, useScreenPond } from './useScreenPond'
import { pondCritical, pondIds, pondSnapshot } from './screenPond.fixtures'
import { catalogWith, fieldIds, fieldSnapshotFixture } from './screenField.fixtures'
const api = vi.hoisted(() => ({ request: vi.fn() })); vi.mock('./api/http', () => ({ request: api.request }))
const account = { displayName: '看屏人', roles: ['VIEWER'] }
function Harness() {
  const state = useScreenPond({ station: pondIds.base, account, permissionVersion: 'v1', enabled: true })
  return <><p data-testid="message">{state.message}</p><p data-testid="field">{state.field?.name ?? ''}</p><p data-testid="pond">{String(state.snapshot?.observations[0]?.value ?? '')}</p>
    <select aria-label="单元" value={state.selected} onChange={event => state.select(event.target.value)}><option value="" />{state.catalog?.items.map(unit => <option key={unit.unit_id} value={unit.unit_id}>{unit.name}</option>)}</select></>
}
const catalog = catalogWith(['POND', 'FIELD'])
function responses(path: string) {
  if (path.endsWith('/ponds')) return Promise.resolve(catalog)
  if (path.includes('pond-critical-alerts')) {
    const exclude = new URLSearchParams(path.split('?')[1]).get('exclude_unit_id') ?? ''
    if (exclude.startsWith('d0000000')) return Promise.reject(new Error('HTTP_404'))
    return Promise.resolve(pondCritical(exclude))
  }
  const unit = path.split('/ponds/')[1].split('/')[0]
  return Promise.resolve(unit.startsWith('d0000000') ? fieldSnapshotFixture(unit) : pondSnapshot(unit))
}
const paths = () => api.request.mock.calls.map(([path]) => String(path))
let timer: MockInstance<typeof setTimeout>
beforeEach(() => { api.request.mockReset(); api.request.mockImplementation(responses); window.localStorage.clear(); timer = vi.spyOn(globalThis, 'setTimeout') })
afterEach(() => { timer.mockRestore() })

it('选地块：用地块结构、60 秒刷新，不请求曲线 / 历史 / 增氧建议，严重预警不带排除参数', async () => {
  render(<Harness />)
  await screen.findByRole('option', { name: '荔枝一区' })
  expect(screen.getByTestId('message')).toHaveTextContent('请选择塘口或地块查看数据')
  fireEvent.change(screen.getByLabelText('单元'), { target: { value: fieldIds.a } })
  await waitFor(() => expect(screen.getByTestId('field')).toHaveTextContent('荔枝一区'))
  expect(screen.getByTestId('message')).toBeEmptyDOMElement()
  expect(paths()).toContain('/screens/' + pondIds.base + '/ponds/' + fieldIds.a + '/snapshot?include_history=false')
  expect(paths().some(path => /series|history-channels|include_advice=true/.test(path))).toBe(false)
  expect(paths().some(path => path.includes('exclude_unit_id=' + fieldIds.a))).toBe(false)
  await waitFor(() => expect(timer.mock.calls.some(([, delay]) => delay === FIELD_POLL_MS)).toBe(true))
  expect(FIELD_POLL_MS).toBe(60_000)
})

it('选塘口：请求和刷新间隔与改前一样', async () => {
  render(<Harness />)
  await screen.findByRole('option', { name: '34号塘' })
  fireEvent.change(screen.getByLabelText('单元'), { target: { value: pondIds.a } })
  await waitFor(() => expect(screen.getByTestId('pond')).toHaveTextContent('6.25'))
  await waitFor(() => expect(paths()).toContain('/screens/' + pondIds.base + '/pond-critical-alerts?exclude_unit_id=' + pondIds.a))
  expect(new Set(paths())).toEqual(new Set([
    '/screens/' + pondIds.base + '/ponds',
    '/screens/' + pondIds.base + '/pond-critical-alerts',
    '/screens/' + pondIds.base + '/ponds/' + pondIds.a + '/snapshot?include_history=false',
    '/screens/' + pondIds.base + '/pond-critical-alerts?exclude_unit_id=' + pondIds.a,
  ]))
  await waitFor(() => expect(timer.mock.calls.some(([, delay]) => delay === 5000)).toBe(true))
  expect(timer.mock.calls.some(([, delay]) => delay === FIELD_POLL_MS)).toBe(false)
  expect(screen.getByTestId('field')).toBeEmptyDOMElement()
})
