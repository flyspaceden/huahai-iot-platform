// 盒子页给旧组件用的塘上下文：请求带对塘，换了盒子以后迟到的回应不要。
import { act, render } from '@testing-library/react'
import { usePondApi } from '../AdminPondContext'
import { boxDetail, ids } from '../test/devicesMock'
import BoxPondProvider from './BoxPondProvider'

const api = vi.hoisted(() => ({ mode: 'api', read: vi.fn(), mutate: vi.fn() }))
vi.mock('../api', () => ({ adminApi: api }))

let pond: ReturnType<typeof usePondApi>
function Probe() { pond = usePondApi(); return null }
const view = (detail = boxDetail()) => <BoxPondProvider detail={detail}><Probe /></BoxPondProvider>
const reasonCode = (code: string) => expect.objectContaining({ reasonCode: code })
const other = () => boxDetail({ box: { ...boxDetail().box, device_id: ids.otherBox, gateway_id: ids.otherBox } })

beforeEach(() => { api.read.mockReset().mockResolvedValue({ ok: true }); api.mutate.mockReset().mockResolvedValue({ ok: true }) })

it('请求带上这台盒子所在的塘；同一台盒子重新读过资料不打断正在做的事', async () => {
  const { rerender } = render(view())
  await pond.read('/gateways/g/configuration')
  expect(api.read).toHaveBeenCalledWith('/gateways/g/configuration?unit_id=' + ids.unit)
  let finish!: (value: unknown) => void
  api.read.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const pending = pond.read('/gateways/g/runtime-status')
  rerender(view())
  finish({ ok: true })
  await expect(pending).resolves.toEqual({ ok: true })
  await pond.mutate('/gateway-app-deployments', 'POST', { gateway_id: 'g' })
  expect(api.mutate).toHaveBeenCalledWith('/gateway-app-deployments?unit_id=' + ids.unit, 'POST', { gateway_id: 'g' })
})

it('换了一台盒子，或者盒子换了地方：以前的回应丢掉', async () => {
  for (const next of [other(), boxDetail({ unit: { ...boxDetail().unit!, unit_id: ids.otherUnit } })]) {
    let finish!: (value: unknown) => void
    api.read.mockImplementation(() => new Promise(resolve => { finish = resolve }))
    const { rerender, unmount } = render(view())
    const late = expect(pond.read('/gateways/g/configuration')).rejects.toEqual(reasonCode('POND_CONTEXT_CHANGED'))
    rerender(view(next))
    finish({ ok: true })
    await late
    unmount()
  }
})

it('权限变了：马上停，资料重新读过才能接着用', async () => {
  const { rerender } = render(view())
  const before = pond
  act(() => {
    window.dispatchEvent(new Event('huahai-permissions-changed'))
    expect(() => before.assert()).toThrow()
  })
  expect(pond.context?.unit).toBeNull()
  await expect(pond.read('/gateways/g/configuration')).rejects.toEqual(reasonCode('POND_REQUIRED'))
  expect(api.read).not.toHaveBeenCalled()
  rerender(view())
  await expect(pond.read('/gateways/g/configuration')).resolves.toEqual({ ok: true })
})

it('塘停用了只能看；没装的盒子没有塘', async () => {
  const stopped = boxDetail({ unit: { ...boxDetail().unit!, status: 'INACTIVE' } })
  const { rerender } = render(view(stopped))
  await pond.read('/gateways/g/configuration')
  await expect(pond.mutate('/gateways/g/configuration', 'POST', {})).rejects.toEqual(reasonCode('COLLECTION_TARGET_INACTIVE'))
  rerender(view(boxDetail({ unit: null })))
  expect(pond.context).toBeNull()
  expect(api.mutate).not.toHaveBeenCalled()
})
