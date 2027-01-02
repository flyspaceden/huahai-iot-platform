import { FarmClient, FarmRequestError } from '../api/farm'
import { isKbTerminal, kbErrorMessage, kbPollDelay, kbRecognitionApi, reuseCommandId } from './kbRecognition.api'
import { kbJob as job } from './testFixtures'

it('kbPollDelay 按约定节奏', () => {
  expect(kbPollDelay(0)).toBe(1000); expect(kbPollDelay(59_999)).toBe(1000)
  expect(kbPollDelay(60_000)).toBe(3000); expect(kbPollDelay(179_999)).toBe(3000)
  expect(kbPollDelay(180_000)).toBeNull()
})
it('listJobs 只带非空筛选并按公司前缀', async () => {
  const request = vi.fn().mockResolvedValue({ items: [], next_cursor: null })
  const client = Object.assign(new FarmClient(), { request })
  await kbRecognitionApi(client, 'org-1').listJobs({ scope: 'all', species_key: 'fish', state: undefined, reviewed: 'no', from: '2026-12-01', to: '', limit: 20 })
  expect(request).toHaveBeenCalledWith('/organizations/org-1/kb-recognition-jobs?scope=all&species_key=fish&reviewed=no&from=2026-12-01&limit=20', 'GET', undefined, undefined)
})
it('retryJob 与 reviewJob 走约定路径与请求体', async () => {
  const request = vi.fn().mockResolvedValue(job()); const api = kbRecognitionApi(Object.assign(new FarmClient(), { request }), 'org-1')
  await api.retryJob('j1', 'c1'); expect(request).toHaveBeenLastCalledWith('/organizations/org-1/kb-recognition-jobs/j1/retry', 'POST', { client_job_id: 'c1' }, undefined)
  await api.reviewJob('j1', { client_command_id: 'r1', verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃' } })
  expect(request).toHaveBeenLastCalledWith('/organizations/org-1/kb-recognition-jobs/j1/reviews', 'POST', { client_command_id: 'r1', verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: '烂鳃' } }, undefined)
})
it.each([
  ['KB_RECOGNITION_DISABLED', 503, 'AI 识别暂未开放。'],
  ['KB_RECOGNITION_PLATFORM_READONLY', 403, '平台账号只能查看和判断，不能发起或重新识别。'],
  ['RESOURCE_NOT_FOUND', 404, '这条识别记录不存在，或你没有查看权限。'],
  ['KB_RECOGNITION_UNIT_NOT_FOUND', 404, '这个塘或地块现在看不到了，请重新选择'],
  ['COMMAND_PAYLOAD_CONFLICT', 409, '这次提交和上一次内容不一致，请重试'],
])('%s 翻成中文', (code, status, text) => {
  expect(kbErrorMessage(new FarmRequestError(code, 'x', status))).toBe(text)
})
it('reuseCommandId 同 key 复用、换 key 换号', () => {
  const slot = { current: null as { key: string; id: string } | null }
  const a = reuseCommandId(slot, 'k1'); expect(reuseCommandId(slot, 'k1')).toBe(a); expect(reuseCommandId(slot, 'k2')).not.toBe(a)
})
it('isKbTerminal', () => {
  expect(isKbTerminal('RUNNING')).toBe(false); expect(isKbTerminal('QUEUED')).toBe(false); expect(isKbTerminal('UNKNOWN')).toBe(true)
})
