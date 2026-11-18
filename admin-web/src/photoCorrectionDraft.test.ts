import { FarmClient, FarmRequestError } from './api/farm'
import { clearPhotoCorrection, hasPhotoCorrection, photoCorrectionScope, readPhotoCorrection, rejectPhotoCorrection, rememberPhotoCorrection, restorePhotoCorrectionValues, resumePhotoCorrection, validatePhotoCorrectionReceipt } from './photoCorrectionDraft'

const scope = { company: 'company', actorId: 'author', photoId: 'photo', local: false }
const command = '00448cbe-1a30-41b4-b6ca-38746d34298a'
const body = { client_command_id: command, expected_version: 1, reason: '只改备注', note: '' }
const values = { reason: '只改备注', note: '', capture_at: '2026-11-07T10:30', unit_id: '', cycle_id: '' }
const receipt = { photo_id: 'photo', record_id: 'record', revision: 2, revision_id: 'revision' }
beforeEach(() => sessionStorage.clear())

it('原操作按公司、作者、照片与服务环境隔离，不存任意操作地址', () => {
  expect(photoCorrectionScope('/organizations/company/photos/photo/corrections', 'author', false)).toEqual(scope)
  expect(photoCorrectionScope('/organizations/company/members/photo', 'author', false)).toBeNull()
  rememberPhotoCorrection(scope, body, values)
  for (const other of [{ ...scope, company: 'other' }, { ...scope, actorId: 'other' }, { ...scope, photoId: 'other' }, { ...scope, local: true }]) expect(readPhotoCorrection(other)).toBeNull()
  expect(hasPhotoCorrection(scope)).toBe(true)
})

it('未知原命令不可替换；明确失败后仅人工恢复的新UUID能替换', () => {
  rememberPhotoCorrection(scope, body, values)
  const next = { ...body, client_command_id: 'e5d840fb-037a-4b98-8e3d-388902129b59', expected_version: 2, note: '人工核对后修改' }
  expect(() => rememberPhotoCorrection(scope, next, values)).toThrow('原照片更正')
  rejectPhotoCorrection(scope, command)
  expect(() => rememberPhotoCorrection(scope, next, values)).toThrow('原照片更正')
  expect(() => rememberPhotoCorrection(scope, body, values, command)).toThrow('原照片更正')
  rememberPhotoCorrection(scope, next, { ...values, note: next.note }, command)
  expect(readPhotoCorrection(scope)?.body).toEqual(next)
  expect(() => clearPhotoCorrection(scope, command)).toThrow('未清除')
  clearPhotoCorrection(scope, next.client_command_id); expect(readPhotoCorrection(scope)).toBeNull()
})

it('恢复只覆盖原请求实际更正的字段，保留服务器新时间和塘，不把旧初始值改回去', () => {
  const draft = rememberPhotoCorrection(scope, body, values)
  const current = { reason: '', note: '别人更新的备注', capture_at: '2026-11-08T11:00', unit_id: 'current-pond', cycle_id: 'current-cycle', category_code: '' }
  expect(restorePhotoCorrectionValues(current, draft)).toEqual({ ...current, reason: values.reason, note: '' })
  const changedTime = { ...draft, body: { ...body, capture_at: null, time_source: 'UNKNOWN' } }
  expect(restorePhotoCorrectionValues(current, changedTime)).toMatchObject({ capture_at: '', _photo_time_unknown: 'true', unit_id: 'current-pond' })
  const knownTime = { ...draft, body: { ...body, capture_at: '2026-11-07T15:30:00Z', time_source: 'USER_REPORTED' } }
  expect(restorePhotoCorrectionValues(current, knownTime, 'UTC')).toMatchObject({ capture_at: '2026-11-07T15:30' })
})

it('本机存储失败或损坏时不提供可发送的新原操作', () => {
  const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw Error('disk full') })
  expect(() => rememberPhotoCorrection(scope, body, values)).toThrow('未发送新操作'); set.mockRestore()
  rememberPhotoCorrection(scope, body, values)
  const key = sessionStorage.key(0)!; sessionStorage.setItem(key, '{broken')
  expect(() => readPhotoCorrection(scope)).toThrow('不完整'); expect(hasPhotoCorrection(scope)).toBe(true)
})

function clientFixture(lookup: () => unknown = () => receipt) {
  const client = new FarmClient()
  const call = vi.spyOn(client, 'request').mockImplementation(async (path, method = 'GET') => {
    if (path.includes('/sync/receipts/')) return lookup() as never
    if (path.endsWith('/bootstrap')) return { organization: { organization_id: scope.company }, member: { user_id: scope.actorId, permissions: ['photos.correct'] } } as never
    if (path.endsWith('/photos/photo')) return { photo_id: 'photo', allowed_actions: ['CORRECT'] } as never
    if (method === 'POST') return receipt as never
    throw Error('unexpected request')
  })
  return { client, call }
}
it('重进未知先查原回执，找到后只确认，不再POST', async () => {
  const h = clientFixture()
  expect(await resumePhotoCorrection(h.client, scope, body)).toEqual(receipt)
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
})
it('只有精确404后校验原身份与当前照片权限，才续原UUID和body', async () => {
  const h = clientFixture(() => { throw new FarmRequestError('RESOURCE_NOT_FOUND', '未找到', 404) })
  await resumePhotoCorrection(h.client, scope, body)
  expect(h.call).toHaveBeenLastCalledWith('/organizations/company/photos/photo/corrections', 'POST', body, undefined, 'author')
})
it.each([{}, { ...receipt, photo_id: 'other' }, { ...receipt, revision: 9 }])('不完整或串照片回执保持未知，不当成404续写：%j', async result => {
  const h = clientFixture(() => result)
  await expect(resumePhotoCorrection(h.client, scope, body)).rejects.toThrow('回执未确认')
  expect(h.call.mock.calls.some(([, method]) => method === 'POST')).toBe(false)
  expect(() => validatePhotoCorrectionReceipt(scope, body, result)).toThrow()
})
