import {afterEach,beforeEach,expect,it,vi} from 'vitest'
import {request,requestScreenDocumentBlob} from './http'
import {sessionCoordinator} from './sessionCoordinator'
import {pondDocument} from '../pondDocument.fixtures'
const path=pondDocument().download_path
beforeEach(()=>vi.stubGlobal('fetch',vi.fn().mockResolvedValue(new Response('original',{headers:{'Content-Type':'application/pdf'}}))))
afterEach(()=>vi.unstubAllGlobals())
it('uses the screen resource with cookie authentication and rejects redirects',async()=>{
 await requestScreenDocumentBlob(path)
 expect(fetch).toHaveBeenCalledWith('/api/iot/admin/v1'+path,expect.objectContaining({method:'GET',credentials:'include',redirect:'error'}))
})
it.each([path+'?token=secret','https://foreign.example/original',path.replace('/versions/1/','/versions/../'),'/organizations/company/media/asset/download'])('rejects an unbound original path %s',async invalid=>{
 await expect(requestScreenDocumentBlob(invalid)).rejects.toThrow('文件路径');expect(fetch).not.toHaveBeenCalled()
})
it.each([401,403])('signals revoked access for HTTP %s before exposing body',async status=>{
 vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({error:{reason_code:'SCOPE_FORBIDDEN',message:'无权读取'}}),{status,headers:{'Content-Type':'application/json'}}))
 const event=status===401?'huahai-admin-session-ended':'huahai-screen-access-ended'
 const ended=vi.fn();window.addEventListener(event,ended)
 try{await expect(requestScreenDocumentBlob(path)).rejects.toMatchObject({status});expect(ended).toHaveBeenCalledOnce()}
 finally{window.removeEventListener(event,ended)}
})
it.each(['original','catalog'])('keeps the screen context on a missing %s',async resource=>{
 vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({error:{reason_code:'RESOURCE_NOT_FOUND'}}),{status:404,headers:{'Content-Type':'application/json'}}))
 const ended=vi.fn();window.addEventListener('huahai-screen-access-ended',ended);window.addEventListener('huahai-admin-session-ended',ended)
 const pending=resource==='original'?requestScreenDocumentBlob(path):request(path.split('/documents/')[0]+'/documents?limit=20')
 try{await expect(pending).rejects.toMatchObject({status:404});expect(ended).not.toHaveBeenCalled()}
 finally{window.removeEventListener('huahai-screen-access-ended',ended);window.removeEventListener('huahai-admin-session-ended',ended)}
})
it('preserves the existing revocation signal for other missing screen resources',async()=>{
 vi.mocked(fetch).mockResolvedValue(new Response(JSON.stringify({error:{reason_code:'RESOURCE_NOT_FOUND'}}),{status:404,headers:{'Content-Type':'application/json'}}))
 const ended=vi.fn();window.addEventListener('huahai-screen-access-ended',ended)
 try{await expect(request(path.split('/documents/')[0]+'/history')).rejects.toMatchObject({status:404});expect(ended).toHaveBeenCalledOnce()}
 finally{window.removeEventListener('huahai-screen-access-ended',ended)}
})
it('rejects an old session body after the authentication epoch changes',async()=>{
 let finish!:(r:Response)=>void;vi.mocked(fetch).mockReturnValue(new Promise(resolve=>{finish=resolve}))
 const pending=requestScreenDocumentBlob(path);await vi.waitFor(()=>expect(fetch).toHaveBeenCalled());sessionCoordinator.bumpEpoch();finish(new Response('old'))
 await expect(pending).rejects.toMatchObject({reasonCode:'ADMIN_SESSION_EPOCH_CHANGED'})
})
