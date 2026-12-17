// 技术详情里的控制：暂停和重新确认各发什么。
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { FarmClient } from '../../api/farm'
import { boxDetail, ids } from '../../test/devicesMock'
import BoxTechnical from './BoxTechnical'

const expected = [{ kind: 'GATEWAY', id: ids.box, version: 3 }]
const snapshot = { generation: 3, deployment_version: 2, unit_id: ids.unit, equipment_set_hash: 'a'.repeat(64) }
const path = (tail: string) => `/collection/gateways/${ids.box}/${tail}`

function setup(state: 'PAUSED' | 'RECONFIRMED', allowed = ['CONTROL_PAUSE', 'CONTROL_RECONFIRM'], confirmable = true) {
  const server = { state, lost: false }
  const request = vi.fn(async (url: string, method = 'GET', _body?: Record<string, unknown>) => {
    if (method === 'GET') return { expected, source: { control: { state: server.state, confirmation_snapshot: server.state === 'PAUSED' && confirmable ? snapshot : null } }, gateways: [], units: [], change: null }
    if (server.lost) { server.lost = false; throw Object.assign(new Error('x'), { reasonCode: 'NETWORK_UNAVAILABLE', status: 0 }) }
    server.state = url.endsWith('/control-pauses') ? 'PAUSED' : 'RECONFIRMED'
    return { change_id: 'c' }
  })
  const client = { request, organizationPath: (_org: string, value: string) => value } as unknown as FarmClient, onSaved = vi.fn()
  render(<BoxTechnical client={client} org={ids.org} detail={boxDetail()} can={action => allowed.includes(action)} placed staff={false} upgrade="" reread={async () => boxDetail()} onDialog={() => {}} onSaved={onSaved} />)
  const details = screen.getByText('技术详情').closest('details')!
  details.open = true
  fireEvent(details, new Event('toggle'))
  return { server, onSaved, posts: () => request.mock.calls.filter(call => call[1] === 'POST') }
}
const send = async (verb: string) => {
  fireEvent.click(await screen.findByRole('button', { name: verb + '控制' }))
  fireEvent.change(screen.getByLabelText('原因'), { target: { value: '现场核对' } })
  fireEvent.click(screen.getByRole('button', { name: verb }))
}

it('暂停：带原因和版本；结果不明时原样重发，做完显示已暂停', async () => {
  const view = setup('RECONFIRMED')
  expect(await screen.findByText('已确认')).toBeInTheDocument()
  view.server.lost = true
  await send('暂停')
  await screen.findByRole('alert')
  fireEvent.click(screen.getByRole('button', { name: '暂停' }))
  await waitFor(() => expect(view.onSaved).toHaveBeenCalledWith('控制已暂停'))
  expect(await screen.findByText('已暂停')).toBeInTheDocument()
  const [first, second] = view.posts()
  expect(first).toEqual([path('control-pauses'), 'POST', { client_command_id: expect.any(String), reason: '现场核对', expected }])
  expect(second).toEqual(first)
})

it('重新确认：交回刚读到的那份核对结果', async () => {
  const view = setup('PAUSED')
  await send('重新确认')
  await waitFor(() => expect(view.onSaved).toHaveBeenCalledWith('控制已重新确认'))
  expect(view.posts()[0]).toEqual([path('control-reconfirmations'), 'POST', { client_command_id: expect.any(String), reason: '现场核对', expected, ...snapshot }])
})

it('只能暂停的人，暂停以后没有重新确认', async () => {
  setup('PAUSED', ['CONTROL_PAUSE'])
  expect(await screen.findByText('已暂停')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /控制$/ })).not.toBeInTheDocument()
})

it('装好以后没换过地方的盒子没有可确认的内容：不说“已暂停”', async () => {
  setup('PAUSED', undefined, false)
  expect(await screen.findByText('还不能远程控制')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: /控制$/ })).not.toBeInTheDocument()
})
