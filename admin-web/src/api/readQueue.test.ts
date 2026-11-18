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

function deferred<T>() { let resolve!: (value:T) => void; const promise=new Promise<T>(done=>{resolve=done}); return {promise,resolve} }
it('排队时立即取消，不等待占用者、不执行任务且保留其余FIFO',async()=>{
 const queue=new ReadQueue(1),gate=deferred<void>(),order:number[]=[]
 const active=queue.run(()=>gate.promise)
 const controller=new AbortController(),cancelledTask=vi.fn(async()=>99)
 const cancelled=queue.run(cancelledTask,controller.signal).catch(error=>error)
 const next=queue.run(async()=>{order.push(2);return 2})
 const last=queue.run(async()=>{order.push(3);return 3})
 controller.abort(new DOMException('取消读取','AbortError'))
 expect(await cancelled).toMatchObject({name:'AbortError'})
 expect(cancelledTask).not.toHaveBeenCalled();expect(order).toEqual([])
 gate.resolve();await active;expect(await next).toBe(2);expect(await last).toBe(3);expect(order).toEqual([2,3])
})
it('调用前已取消不排队也不占名额，保留取消原因',async()=>{
 const queue=new ReadQueue(1),controller=new AbortController(),task=vi.fn(async()=>0)
 const reason=new Error('timeout');controller.abort(reason)
 await expect(queue.run(task,controller.signal)).rejects.toBe(reason)
 expect(task).not.toHaveBeenCalled();expect(await queue.run(async()=>1)).toBe(1)
})
it('取得名额但任务尚未开始时取消仍释放名额',async()=>{
 const queue=new ReadQueue(1),controller=new AbortController(),task=vi.fn(async()=>0)
 const pending=queue.run(task,controller.signal);const rejected=expect(pending).rejects.toMatchObject({name:'AbortError'})
 controller.abort();await rejected;expect(task).not.toHaveBeenCalled();expect(await queue.run(async()=>1)).toBe(1)
})
it('已开始任务由原signal中止，结算后才释放名额',async()=>{
 const queue=new ReadQueue(1),controller=new AbortController(),started=deferred<void>()
 const first=queue.run(()=>new Promise<void>((_,reject)=>{started.resolve();controller.signal.addEventListener('abort',()=>reject(controller.signal.reason),{once:true})}),controller.signal)
 const rejected=expect(first).rejects.toMatchObject({name:'AbortError'})
 await started.promise
 const next=vi.fn(async()=>2),second=queue.run(next)
 expect(next).not.toHaveBeenCalled();controller.abort();await rejected;expect(await second).toBe(2)
})
it('已运行但未结算的任务不因signal提前释放并发槽',async()=>{
 const queue=new ReadQueue(1),controller=new AbortController(),gate=deferred<void>(),started=deferred<void>()
 const first=queue.run(async()=>{started.resolve();await gate.promise},controller.signal)
 await started.promise;const next=vi.fn(async()=>2),second=queue.run(next)
 controller.abort();await Promise.resolve();expect(next).not.toHaveBeenCalled()
 gate.resolve();await first;expect(await second).toBe(2)
})
