import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import FarmWorkspace from './FarmWorkspace'
import { readPhotoCorrection } from './photoCorrectionDraft'

const company = '10000000-0000-4000-8000-000000000094'
const scope = { company, actorId: 'author', photoId: 'photo', local: false }
const reply = (data: unknown, status = 200) => new Response(JSON.stringify(status < 400 ? { data } : { error: data }), { status, headers: { 'Content-Type': 'application/json' } })
function fixture(mode: 'conflict' | 'lost-saved' | 'lost-before') {
  let version = 1, note = '原备注', capture = '2026-11-07T15:30:00Z'
  const writes: Array<Record<string, unknown>> = [], receipts = new Map<string, Record<string, unknown>>()
  const photo = () => ({ photo_id: 'photo', record_id: 'record', organization_id: company, asset_id: 'asset', current_version: version, assignment_version: 1, assignment_state: 'UNIT_ONLY', unit_id: 'pond', unit_name: '测试塘', category_code: 'NORMAL', note, capture_at: capture, effective_capture_at: capture, time_source: 'USER_REPORTED', time_basis: 'USER_REPORTED', allowed_actions: ['CORRECT'] })
  vi.stubGlobal('fetch', vi.fn(async (input: string, init: RequestInit = {}) => {
    const path = String(input), clean = path.split('?')[0]
    if (clean.endsWith('/auth/session/bootstrap')) return reply({ csrf_token: 'synthetic-only' })
    if (clean.endsWith('/me/companies')) return reply({ items: [{ organization_id: company, name: '照片恢复公司' }], has_more: false })
    if (clean.endsWith('/auth/company-context')) return reply({ access_token: 'synthetic-only' })
    if (clean.endsWith('/bootstrap')) return reply({ organization: { organization_id: company, name: '照片恢复公司' }, member: { user_id: 'author', role_code: 'FARMER', permissions: ['photos.read', 'photos.correct'] }, stations: [], groups: [], units: [], species: [], warehouses: [], feed_products: [], feed_lots: [], templates: [], capabilities: { photo_upload: false, pond_maps: false, counting: false, iot_read: false }, business_timezones: {} })
    if (clean.endsWith('/photos')) return reply({ items: [photo()], has_more: false })
    if (clean.endsWith('/photos/photo')) return reply(photo())
    if (clean.includes('/sync/receipts/')) { const value = receipts.get(clean.split('/').at(-1)!); return value ? reply(value) : reply({ reason_code: 'RESOURCE_NOT_FOUND', message: '未查到原回执' }, 404) }
    if (clean.endsWith('/photos/photo/corrections') && init.method === 'POST') {
      const body = JSON.parse(String(init.body)); writes.push(body)
      if (writes.length === 1 && mode === 'conflict') { version = 2; note = '别人已保存的备注'; capture = '2026-11-08T16:00:00Z' }
      if (writes.length === 1 && mode === 'lost-before') throw new TypeError('测试注入发送前中断')
      if (body.expected_version !== version) return reply({ reason_code: 'VERSION_CONFLICT', message: '已有新版本' }, 409)
      version++; if ('note' in body) note = body.note
      const receipt = { photo_id: 'photo', record_id: 'record', revision: version, revision_id: 'revision-' + version, receipt_id: 'receipt-' + version, effect_status: 'POSTED', review_status: 'PENDING' }
      receipts.set(body.client_command_id, receipt)
      if (writes.length === 1 && mode === 'lost-saved') throw new TypeError('测试注入已保存后丢回执')
      return reply(receipt)
    }
    return reply({ items: [], has_more: false })
  }))
  return { writes, photo, newer() { version = 2; note = '别人已保存的备注'; capture = '2026-11-08T16:00:00Z' } }
}
beforeEach(() => { sessionStorage.clear(); window.history.replaceState(null, '', '/') })
afterEach(() => vi.unstubAllGlobals())
async function openWorkspace() {
  const view = render(<FarmWorkspace />)
  await screen.findByRole('option', { name: '照片恢复公司' }); fireEvent.change(screen.getByLabelText('当前公司'), { target: { value: company } })
  fireEvent.click(await screen.findByRole('button', { name: '照片管理' })); return view
}
async function edit() {
  fireEvent.click(await screen.findByRole('button', { name: '查看详情' })); fireEvent.click(await screen.findByRole('button', { name: '更正照片内容与归属' }))
  return within(await screen.findByRole('dialog', { name: '更正照片内容与归属' }))
}
function fillAndSave(dialog: ReturnType<typeof within>) {
  fireEvent.change(dialog.getByLabelText('更正／撤销原因'), { target: { value: '仅更正本人备注' } }); fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '本人失败草稿' } }); fireEvent.click(dialog.getByRole('button', { name: '更正照片内容与归属' }))
}

it('已知409关闭重进可恢复，手动更正才用新UUID，保留服务器新拍摄时间', async () => {
  const f = fixture('conflict'); await openWorkspace(); let dialog = await edit(); fillAndSave(dialog)
  await dialog.findByRole('alert'); fireEvent.click(dialog.getByRole('button', { name: '关闭' }))
  dialog = await edit(); const restore = await dialog.findByRole('button', { name: '恢复未保存的照片草稿' })
  expect(dialog.getByLabelText('备注')).toHaveValue('别人已保存的备注'); expect(readPhotoCorrection(scope)?.state).toBe('REJECTED')
  fireEvent.click(restore); await waitFor(() => expect(dialog.getByLabelText('备注')).toHaveValue('本人失败草稿'))
  fireEvent.change(dialog.getByLabelText('备注'), { target: { value: '人工核对后的备注' } }); fireEvent.click(dialog.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(readPhotoCorrection(scope)).toBeNull()); expect(f.writes).toHaveLength(2)
  expect(f.writes[1]).toMatchObject({ expected_version: 2, note: '人工核对后的备注' }); expect(f.writes[1]).not.toHaveProperty('capture_at'); expect(f.writes[1].client_command_id).not.toBe(f.writes[0].client_command_id)
})

it('未知结果重开先核对原UUID回执，已保存时不产生第二次POST', async () => {
  const f = fixture('lost-saved'); let view = await openWorkspace(); const dialog = await edit(); fillAndSave(dialog)
  await dialog.findByRole('button', { name: '用原操作重试' }); const frozen = readPhotoCorrection(scope)
  expect(frozen?.state).toBe('UNKNOWN'); view.unmount(); view = await openWorkspace(); const reopened = await edit()
  expect(reopened.getByLabelText('备注')).toBeDisabled(); expect(readPhotoCorrection(scope)?.body).toEqual(frozen?.body)
  fireEvent.click(reopened.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(readPhotoCorrection(scope)).toBeNull())
  expect(f.writes).toHaveLength(1); expect(f.photo().current_version).toBe(2); view.unmount()
})

it('未知原请求明确409后转失败稿，再由人工恢复新版本新UUID', async () => {
  const f = fixture('lost-before'); let view = await openWorkspace(); const dialog = await edit(); fillAndSave(dialog)
  await dialog.findByRole('button', { name: '用原操作重试' }); f.newer(); view.unmount(); view = await openWorkspace(); let reopened = await edit()
  fireEvent.click(reopened.getByRole('button', { name: '用原操作重试' })); await waitFor(() => expect(readPhotoCorrection(scope)?.state).toBe('REJECTED'))
  expect(f.writes).toHaveLength(2); expect(f.writes[1]).toEqual(f.writes[0])
  fireEvent.click(reopened.getByRole('button', { name: '关闭' })); reopened = await edit(); fireEvent.click(await reopened.findByRole('button', { name: '恢复未保存的照片草稿' }))
  await waitFor(() => expect(reopened.getByLabelText('备注')).toHaveValue('本人失败草稿')); fireEvent.change(reopened.getByLabelText('备注'), { target: { value: '已读当前版本再保存' } }); fireEvent.click(reopened.getByRole('button', { name: '更正照片内容与归属' }))
  await waitFor(() => expect(readPhotoCorrection(scope)).toBeNull()); expect(f.writes).toHaveLength(3); expect(f.writes[2].client_command_id).not.toBe(f.writes[0].client_command_id); expect(f.writes[2]).toMatchObject({ expected_version: 2, note: '已读当前版本再保存' }); view.unmount()
})

it('明确放弃仅清本机失败稿，不提交或改写照片历史', async () => {
  const f = fixture('conflict'); await openWorkspace(); let dialog = await edit(); fillAndSave(dialog); await dialog.findByRole('alert'); fireEvent.click(dialog.getByRole('button', { name: '关闭' })); dialog = await edit()
  fireEvent.click(await dialog.findByRole('button', { name: '放弃这份照片草稿' })); await waitFor(() => expect(readPhotoCorrection(scope)).toBeNull()); expect(f.writes).toHaveLength(1); expect(f.photo()).toMatchObject({ current_version: 2, note: '别人已保存的备注' })
})
