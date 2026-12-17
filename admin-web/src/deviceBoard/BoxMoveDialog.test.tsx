// 盒子换地方、有探头留在原处：先登记留下的、更新设置，再换盒子；中途停下能接着做。
import { useState } from 'react'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { FarmRequestError, type FarmClient } from '../api/farm'
import type { Device } from './api'
import BoxMoveDialog from './BoxMoveDialog'

const device = (over: Partial<Device>): Device => ({
  kind: 'GATEWAY', kind_label: '盒子', device_id: 'g1', gateway_id: 'g1', name: '1号盒', unit_id: 'u1', unit_name: '1号塘',
  station_id: 's1', installed: true, last_data_at: '2026-11-18T03:00:00Z', data_status: 'NORMAL', data_status_label: '正常',
  needs_review: false, open_orders: 0, can_move: true, expected: [{ kind: 'GATEWAY', id: 'g1', version: 1 }], ...over,
})

describe('探头跟着盒子走；不跟着走的先留在原处，再换盒子', () => {
  const probe = (over: Partial<Device>) => device({ kind: 'SENSOR', kind_label: '探头', can_move: false, ...over })
  const g1 = device({})
  const g2 = device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒' })
  const s1 = probe({ device_id: 's1', gateway_id: 'g1', name: '溶氧探头', address: 3, bus_id: 'rs485-2' })
  const s2 = probe({ device_id: 's2', gateway_id: 'g1', name: 'pH探头', address: 5, bus_id: 'rs485-1' })
  const units = [{ unit_id: 'u1', station_id: 's1', name: '1号塘' }, { unit_id: 'u2', station_id: 's1', name: '2号塘' }, { unit_id: 'u9', station_id: 's9', name: '外基地塘' }]
  const options = (source: string) => ({
    kind: 'TRANSFER', source_id: source, expected: [{ kind: 'SENSOR', id: source, version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 1 }],
    source: { config_revision: 7, current_installation: { gateway_id: 'g1' } }, units: [],
    gateways: [{ gateway_id: 'g1', name: '1号盒', version: 1, config_revision: 7, buses: [{ bus_id: 'rs485-1' }], current_deployment: { unit_id: 'u1' } },
      { gateway_id: 'g2', name: '2号盒', version: 4, config_revision: 9, buses: [{ bus_id: 'rs485-1' }, { bus_id: 'rs485-2' }], current_deployment: { unit_id: 'u1' } }],
  })
  const plan = { change_id: 'ch-1', source: { gateway_id: 'g1', expected_config_revision: 7, plan_hash: 'a'.repeat(64), requires_point_creation: false }, target: { gateway_id: 'g2', expected_config_revision: 9, plan_hash: 'b'.repeat(64), requires_point_creation: false } }
  type Handler = (path: string, method: string, body: unknown) => unknown
  /** 弹窗做完就关掉，留下给页面的那句话。 */
  function Host({ client, items, canSync }: { client: FarmClient; items: Device[]; canSync: boolean }) {
    const [said, setSaid] = useState('')
    return said ? <p role="status">{said}</p> : <BoxMoveDialog client={client} org="o" device={items[0]} items={items} units={units} canSync={canSync} onClose={() => {}} onDone={setSaid} />
  }
  function mountMove(items: () => Device[], handler: Handler = () => undefined, canSync = true) {
    const calls: Array<[string, string, unknown]> = []
    const request = async (path: string, method = 'GET', body?: unknown) => {
      calls.push([path, method, body])
      const custom = handler(path, method, body)
      if (custom instanceof Error) throw custom
      if (custom !== undefined) return custom
      if (path.endsWith('/device-board')) return { items: items() }
      if (path.includes('/collection/options?')) return options(new URLSearchParams(path.split('?')[1]).get('source_id')!)
      if (method === 'POST' && path.endsWith('/transfers')) return { change_id: 'ch-1', review_status: 'EXEMPT', configuration_plan: null }
      if (method === 'GET' && path.endsWith('/configuration-plan')) return plan
      return { receipt_id: 'r' }
    }
    render(<Host client={{ request, organizationPath: (org: string, path: string) => `/organizations/${org}${path}` } as unknown as FarmClient} items={items()} canSync={canSync} />)
    return calls
  }
  const openBoxMove = () => screen.findByRole('dialog', { name: /换地方/ })
  const posts = (calls: Array<[string, string, unknown]>) => calls.filter(([, method]) => method === 'POST').map(([path, , body]) => [path.split('/').slice(-1)[0], body as Record<string, unknown>] as const)

  it('列出盒子上的探头，默认全部跟着走；只列同一基地的其他地方；确认后只登记盒子换地方', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2])
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })).toBeChecked()
    expect(within(dialog).getByRole('checkbox', { name: '探头 · pH探头' })).toBeChecked()
    const unit = within(dialog).getByLabelText(/^换到哪里/)
    expect(within(unit).queryByRole('option', { name: '外基地塘' })).not.toBeInTheDocument()
    expect(within(unit).queryByRole('option', { name: '1号塘' })).not.toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('请选择换到哪里')
    fireEvent.change(unit, { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换地方：1号盒 → 2号塘，2 只探头跟着一起换过去'))
    const sent = posts(calls)
    expect(sent.map(([kind]) => kind)).toEqual(['deployment-moves'])
    expect(calls.find(([path]) => path.endsWith('/deployment-moves'))![0]).toBe('/organizations/o/collection/gateways/g1/deployment-moves')
    expect(sent[0][1]).toMatchObject({ target_unit_id: 'u2', reason: '换地方', expected: [{ kind: 'GATEWAY', id: 'g1', version: 1 }] })
  })

  it('原处没有别的盒子时不能取消勾选，并说明探头只能跟着盒子走', async () => {
    mountMove(() => [g1, s1])
    const dialog = await openBoxMove()
    expect(within(dialog).getByText('原处没有别的盒子，探头只能跟着盒子走')).toBeInTheDocument()
    const check = within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })
    expect(check).toBeChecked()
    expect(check).toBeDisabled()
  })

  it('取消勾选的探头先留在原处（预填现在的地址，接在哪一路要选），登记成功并更新设置后才换盒子，盒子用最新版本', async () => {
    let moved = false
    const calls = mountMove(() => [moved ? device({ expected: [{ kind: 'GATEWAY', id: 'g1', version: 3 }] }) : g1, g2, s1, s2], (path, method) => {
      if (method === 'POST' && path.endsWith('/transfers')) { moved = true; return undefined }
      return undefined
    })
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    const stay = within(dialog).getByRole('group', { name: '探头 · 溶氧探头 留在原处' })
    expect(within(stay).getByLabelText(/^留在原处：接到哪台盒子/)).toHaveValue('g2')
    expect(within(stay).getByLabelText(/^探头地址/)).toHaveValue('3')
    expect(await within(stay).findByLabelText(/^接在哪一路/)).toHaveValue('')
    fireEvent.change(within(stay).getByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换地方：1号盒 → 2号塘，1 只探头跟着一起换过去；1 只探头留在原处'))
    const sent = posts(calls)
    expect(sent.map(([kind, body]) => kind === 'imports' ? `imports:${body.side}` : kind)).toEqual(['transfers', 'imports:SOURCE', 'imports:TARGET', 'deployment-moves'])
    expect(calls.find(([path, method]) => method === 'POST' && path.endsWith('/transfers'))![0]).toBe('/organizations/o/collection/sensor-assets/s1/transfers')
    expect(sent[0][1]).toMatchObject({ target_gateway_id: 'g2', target_bus_id: 'rs485-2', target_modbus_address: 3, source_config_revision: 7, target_config_revision: 9, reason: '换地方',
      expected: [{ kind: 'SENSOR', id: 's1', version: 2 }, { kind: 'GATEWAY', id: 'g1', version: 1 }, { kind: 'GATEWAY', id: 'g2', version: 4 }] })
    // 留下的探头比盒子早一秒：时间线上先留在原处，再搬盒子
    expect(Date.parse(sent[3][1].occurred_at as string) - Date.parse(sent[0][1].occurred_at as string)).toBe(1000)
    expect(sent[3][1]).toMatchObject({ target_unit_id: 'u2', expected: [{ kind: 'GATEWAY', id: 'g1', version: 3 }] })
  })

  it('留下探头这一步结果不明时停下、不换盒子；重试用原操作编号原内容，接着做完', async () => {
    let attempts = 0
    const calls = mountMove(() => [g1, g2, s1, s2], (path, method) => {
      if (method === 'POST' && path.endsWith('/transfers') && (attempts += 1) === 1) return new FarmRequestError('HTTP_500', '服务暂时不可用', 500)
      return undefined
    })
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    const progress = await within(dialog).findByRole('list', { name: '换地方进度' })
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 1 步没成功，后面的步骤还没做'))
    const items = within(progress).getAllByRole('listitem')
    expect(items).toHaveLength(3)
    expect(items[0]).toHaveTextContent('探头 · 溶氧探头 留在原处，接到 2号盒')
    expect(items[0]).toHaveTextContent('没成功')
    expect(within(items[0]).getByRole('alert')).toHaveTextContent('服务暂时不可用')
    expect(items[2]).toHaveTextContent('1号盒 换到 2号塘，1 只探头跟着一起换过去')
    expect(items[2]).toHaveTextContent('待做')
    expect(posts(calls).some(([kind]) => kind === 'deployment-moves')).toBe(false)
    fireEvent.click(within(dialog).getByRole('button', { name: '重试剩下的步骤' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换地方：1号盒 → 2号塘'))
    const transfers = posts(calls).filter(([kind]) => kind === 'transfers').map(([, body]) => body)
    expect(transfers).toHaveLength(2)
    expect(transfers[1]).toEqual(transfers[0])
    expect(transfers[0].client_command_id).toEqual(expect.any(String))
    expect(posts(calls).map(([kind]) => kind).slice(-1)).toEqual(['deployment-moves'])
  })

  it('换盒子被拒（版本冲突）时已完成的步骤不重做；重试重读最新版本、换新操作编号；关闭时说明做到哪一步', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2], (path, method) => (method === 'POST' && path.endsWith('/deployment-moves') ? new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409) : undefined))
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 3 步没成功'))
    const items = within(within(dialog).getByRole('list', { name: '换地方进度' })).getAllByRole('listitem')
    expect(items[0]).toHaveTextContent('已完成')
    expect(items[1]).toHaveTextContent('已完成')
    expect(within(items[2]).getByRole('alert')).toHaveTextContent('设备刚被别人改过')
    const boardReads = () => calls.filter(([path]) => path.endsWith('/device-board')).length
    const before = boardReads()
    fireEvent.click(within(dialog).getByRole('button', { name: '重试剩下的步骤' }))
    await waitFor(() => expect(posts(calls).filter(([kind]) => kind === 'deployment-moves')).toHaveLength(2))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 3 步没成功'))
    expect(boardReads()).toBe(before + 1)
    const moves = posts(calls).filter(([kind]) => kind === 'deployment-moves').map(([, body]) => body.client_command_id)
    expect(moves[0]).not.toEqual(moves[1])
    expect(posts(calls).filter(([kind]) => kind === 'transfers')).toHaveLength(1)
    fireEvent.click(within(dialog.querySelector('.ds-overlay__foot') as HTMLElement).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('还没换完：盒子还在原处（已完成 2 步）。可以再点“换地方”接着做'))
  })

  const pendingOf = (plan: 'SOURCE' | 'TARGET', gateway: string) => ({ change_id: 'ch-9', plan, gateway_id: gateway })

  it('没有改设置的权限也可以把探头留在原处：只登记，说明设置还没发到', async () => {
    const calls = mountMove(() => [g1, g2, s1, s2], undefined, false)
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    const check = within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' })
    expect(check).toBeEnabled()
    fireEvent.click(check)
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('1 只探头留在原处（设置还没发到盒子'))
    expect(posts(calls).map(([kind]) => kind)).toEqual(['transfers', 'deployment-moves'])
  })

  it('没有权限时中途关闭：照实说哪只探头已接到原处的盒子、设置还没发到', async () => {
    mountMove(() => [g1, g2, s1, s2], (path, method) => (method === 'POST' && path.endsWith('/deployment-moves') ? new FarmRequestError('VERSION_CONFLICT', '版本冲突', 409) : undefined), false)
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.change(await within(dialog).findByLabelText(/^接在哪一路/), { target: { value: 'rs485-2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(within(dialog).getByRole('status')).toHaveTextContent('第 2 步没成功'))
    fireEvent.click(within(dialog.querySelector('.ds-overlay__foot') as HTMLElement).getByRole('button', { name: '关闭' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('探头 · 溶氧探头 已接到原处的盒子，但设置还没发到，发到以前没有读数。请到盒子页点“再发一次”'))
  })

  it('列出上次没发完的设置；有权限时先发完再换盒子，已经存过的那一侧不再存', async () => {
    const box = device({ config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1')] })
    const other = device({ device_id: 'g2', gateway_id: 'g2', name: '2号盒', config_pending: true, pending_changes: [pendingOf('TARGET', 'g2')] })
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [box, other, left], (path, method) => (method === 'GET' && path.endsWith('/changes/ch-9/configuration-plan') ? { ...plan, change_id: 'ch-9', source: { ...plan.source, already_configured: true } } : undefined))
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('note')).toHaveTextContent('探头 · 留下的探头 上次换盒后的设置还没发到盒子，发到以前没有读数。这次会先发完')
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换地方：1号盒 → 2号塘'))
    expect(posts(calls).map(([kind, body]) => kind === 'imports' ? `imports:${body.side}` : kind)).toEqual(['imports:TARGET', 'deployment-moves'])
    expect(calls.filter(([path]) => path.includes('/changes/ch-9/configuration-plan/imports')).every(([, , body]) => typeof (body as { client_command_id?: string }).client_command_id === 'string')).toBe(true)
  })

  it('没有权限时说明还有设置没发到，不挡换地方', async () => {
    const box = device({ config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1')] })
    const left = probe({ device_id: 's3', gateway_id: 'g2', name: '留下的探头', config_pending: true, pending_changes: [pendingOf('SOURCE', 'g1'), pendingOf('TARGET', 'g2')] })
    const calls = mountMove(() => [box, g2, left], undefined, false)
    const dialog = await openBoxMove()
    expect(within(dialog).getByRole('note')).toHaveTextContent('请到盒子页点“再发一次”；不影响这次换地方')
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('已换地方'))
    expect(posts(calls).map(([kind]) => kind)).toEqual(['deployment-moves'])
  })

  it('原处的盒子有两路：没选接在哪一路不提交；还没有设置的盒子说明怎么办', async () => {
    const calls = mountMove(() => [g1, g2, s1])
    const dialog = await openBoxMove()
    fireEvent.change(within(dialog).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(dialog).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    await within(dialog).findByLabelText(/^接在哪一路/)
    fireEvent.click(within(dialog).getByRole('button', { name: '确认换地方' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('接在哪一路')
    expect(posts(calls)).toHaveLength(0)
    cleanup()
    const empty = mountMove(() => [g1, g2, s1], path => path.includes('/options?') ? { ...options('s1'), gateways: [{ ...options('s1').gateways[1], buses: [] }] } : undefined)
    const again = await openBoxMove()
    fireEvent.change(within(again).getByLabelText(/^换到哪里/), { target: { value: 'u2' } })
    fireEvent.click(within(again).getByRole('checkbox', { name: '探头 · 溶氧探头' }))
    fireEvent.click(within(again).getByRole('button', { name: '确认换地方' }))
    expect(await within(again).findByRole('alert')).toHaveTextContent('还没有设置')
    expect(posts(empty)).toHaveLength(0)
  })
})
