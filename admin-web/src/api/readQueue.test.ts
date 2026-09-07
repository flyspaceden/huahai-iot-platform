import { ReadQueue } from './readQueue'
it('最多四个并发读取，所有任务完成后释放队列', async () => {
  const queue = new ReadQueue(4)
  let active = 0, maximum = 0
  const values = await Promise.all(Array.from({ length: 17 }, (_, i) => queue.run(async () => {
    active++; maximum = Math.max(maximum, active)
    await new Promise(resolve => setTimeout(resolve, 2))
    active--; return i
  })))
  expect(maximum).toBe(4)
  expect(active).toBe(0)
  expect(values).toHaveLength(17)
})
it('异常任务释放名额，不堵住后续读取', async () => {
  const queue = new ReadQueue(1)
  const first = queue.run(async () => { throw new Error('failed') }).catch(e => e.message)
  const second = queue.run(async () => 'done')
  expect(await first).toBe('failed'); expect(await second).toBe('done')
})
