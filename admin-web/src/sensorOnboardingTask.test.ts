import { emptyTask, restoreTask, storeTask } from './sensorOnboardingTask'
beforeEach(() => sessionStorage.clear())
it('isolates account/base keys, tolerates unavailable storage, and rejects malformed/expired progress', () => {
  const task = emptyTask('gateway')
  expect(storeTask('account-a:base-1', task)).toBe(true)
  expect(restoreTask('account-a:base-1')).toEqual(task)
  expect(restoreTask('account-b:base-1')).toBeUndefined()
  expect(restoreTask('account-a:base-2')).toBeUndefined()
  expect(restoreTask(undefined)).toBeUndefined()
  for (const value of ['{', JSON.stringify({ at: Date.now(), task: { ...task, step: 2, address: 0 } }), JSON.stringify({ at: Date.now() - 8 * 86400000, task }), JSON.stringify({ at: Date.now(), task: { ...task, installation: { preview: { target: 'bad' } } } })]) {
    sessionStorage.setItem('bad', value); expect(restoreTask('bad')).toBeUndefined()
  }
})
