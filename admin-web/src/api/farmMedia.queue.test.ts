import {waitFor} from '@testing-library/react'
import {afterEach,expect,it,vi} from 'vitest'
import {httpAdapter,requestFarmBlob} from './http'
import {sessionCoordinator} from './sessionCoordinator'
const path='/organizations/company-a/media/file-a/download',grant='a'.repeat(64)+'.'+'b'.repeat(64)
const image=()=>new Response('synthetic file',{headers:{'Content-Type':'image/png'}})
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals();httpAdapter.clearLocalSession()})
it('排队文件先等读取名额，不阻塞已排队的会话续期',async()=>{
 const held:Array<(response:Response)=>void>=[],order:string[]=[]
 const fetcher=vi.fn(()=>{order.push('fetch-'+(order.filter(value=>value.startsWith('fetch-')).length+1));return held.length<4?new Promise<Response>(resolve=>held.push(resolve)):Promise.resolve(image())})
 vi.stubGlobal('fetch',fetcher)
 const reads=Array.from({length:5},()=>requestFarmBlob(path,grant))
 let change:Promise<unknown>|undefined
 try{
  await waitFor(()=>expect(held).toHaveLength(4))
  change=sessionCoordinator.runExclusive(async()=>{order.push('session-change')})
  held.forEach(resolve=>resolve(image()))
  await change;await Promise.all(reads)
  expect(order.indexOf('session-change')).toBeLessThan(order.indexOf('fetch-5'))
 }finally{held.forEach(resolve=>resolve(image()));await Promise.allSettled([...reads,...(change?[change]:[])])}
})
it('等待读取名额时换账号，旧文件不会借新会话发送',async()=>{
 const held:Array<(response:Response)=>void>=[]
 const fetcher=vi.fn(()=>new Promise<Response>(resolve=>held.push(resolve)))
 vi.stubGlobal('fetch',fetcher)
 const reads=Array.from({length:5},()=>requestFarmBlob(path,grant).catch(error=>error))
 try{
  await waitFor(()=>expect(held).toHaveLength(4))
  httpAdapter.clearLocalSession();held.forEach(resolve=>resolve(image()))
  const results=await Promise.all(reads)
  expect(fetcher).toHaveBeenCalledTimes(4)
  expect(results.every(error=>error.reasonCode==='ADMIN_SESSION_EPOCH_CHANGED')).toBe(true)
 }finally{held.forEach(resolve=>resolve(image()));await Promise.allSettled(reads)}
})
it('排队期间取消文件，取得名额后不发出请求并释放名额',async()=>{
 const held:Array<(response:Response)=>void>=[]
 const fetcher=vi.fn(()=>held.length<4?new Promise<Response>(resolve=>held.push(resolve)):Promise.resolve(image()))
 vi.stubGlobal('fetch',fetcher)
 const reads=Array.from({length:4},()=>requestFarmBlob(path,grant))
 const caller=new AbortController(),canceled=requestFarmBlob(path,grant,caller.signal).catch(error=>error)
 try{
  await waitFor(()=>expect(held).toHaveLength(4));caller.abort();held.forEach(resolve=>resolve(image()))
  await Promise.all(reads)
  expect(await canceled).toMatchObject({name:'AbortError'})
  expect(fetcher).toHaveBeenCalledTimes(4)
  expect(await requestFarmBlob(path,grant)).toBeInstanceOf(Blob)
  expect(fetcher).toHaveBeenCalledTimes(5)
 }finally{caller.abort();held.forEach(resolve=>resolve(image()));await Promise.allSettled([...reads,canceled])}
})
it.each(['fetch','body'])('调用方取消%s阶段仍保留AbortError，并释放共享会话锁',async stage=>{
 const caller=new AbortController();let entered=false
 const pending=(_url:string,init:RequestInit)=>new Promise<Response>((resolve,reject)=>{
  const rejectAbort=()=>reject(new DOMException('canceled','AbortError'))
  if(stage==='fetch'){entered=true;init.signal?.addEventListener('abort',rejectAbort,{once:true});return}
  resolve({status:200,redirected:false,blob:()=>new Promise<Blob>((_yes,no)=>{entered=true;init.signal?.addEventListener('abort',()=>no(new DOMException('canceled','AbortError')),{once:true})})} as Response)
 })
 const fetcher=vi.fn(pending);vi.stubGlobal('fetch',fetcher)
 const read=requestFarmBlob(path,grant,caller.signal).catch(error=>error)
 try{
  await waitFor(()=>expect(entered).toBe(true));caller.abort()
  expect(await read).toMatchObject({name:'AbortError'})
  await expect(sessionCoordinator.runExclusive(async()=>'released')).resolves.toBe('released')
  fetcher.mockResolvedValueOnce(image())
  expect(await requestFarmBlob(path,grant)).toBeInstanceOf(Blob)
 }finally{caller.abort();await read}
})
it('读取401响应体时取消不误注销会话',async()=>{
 const caller=new AbortController(),ended=vi.fn();let entered=false
 vi.stubGlobal('fetch',vi.fn(async()=>({
  status:401,redirected:false,
  json:()=>new Promise((_resolve,reject)=>{
   entered=true
   caller.signal.addEventListener('abort',()=>reject(new DOMException('canceled','AbortError')),{once:true})
  }),
 } as Response)))
 window.addEventListener('huahai-admin-session-ended',ended)
 const read=requestFarmBlob(path,grant,caller.signal).catch(error=>error)
 try{await waitFor(()=>expect(entered).toBe(true));caller.abort();expect(await read).toMatchObject({name:'AbortError'});expect(ended).not.toHaveBeenCalled()}
 finally{caller.abort();await read;window.removeEventListener('huahai-admin-session-ended',ended)}
})
it.each(['fetch','body'])('%s失败释放名额，后续文件和会话操作可继续',async stage=>{
 const fetcher=vi.fn().mockImplementationOnce(async()=>{if(stage==='fetch')throw new TypeError('synthetic failure');return{status:200,redirected:false,blob:async()=>{throw new TypeError('synthetic body failure')}}}).mockResolvedValue(image())
 vi.stubGlobal('fetch',fetcher)
 await expect(requestFarmBlob(path,grant)).rejects.toBeInstanceOf(Error)
 await expect(sessionCoordinator.runExclusive(async()=>'released')).resolves.toBe('released')
 expect(await requestFarmBlob(path,grant)).toBeInstanceOf(Blob)
})
it('持续下载不新增总时长门槛，完整响应体结束前仍持有共享会话锁',async()=>{
 let finish!:(value:Blob)=>void
 const timeout=vi.spyOn(AbortSignal,'timeout')
 vi.stubGlobal('fetch',vi.fn(async()=>({status:200,redirected:false,blob:()=>new Promise<Blob>(resolve=>{finish=resolve})}) as Response))
 const read=requestFarmBlob(path,grant)
 let changed=false,change:Promise<unknown>|undefined
 try{
  await waitFor(()=>expect(finish).toBeTypeOf('function'));expect(timeout).not.toHaveBeenCalled()
  change=sessionCoordinator.runExclusive(async()=>{changed=true})
  await Promise.resolve();expect(changed).toBe(false)
  finish(new Blob(['complete'],{type:'application/pdf'}));await read;await change
  expect(changed).toBe(true)
 }finally{finish?.(new Blob(['complete']));await Promise.allSettled([read,...(change?[change]:[])])}
})
