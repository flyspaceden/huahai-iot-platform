import { render,waitFor } from '@testing-library/react'
import { beforeEach,expect,it,vi } from 'vitest'
import App from './App'
import { demoAdapter } from './api/demo'
const {api}=vi.hoisted(()=>({api:{mode:'api',restoreSession:vi.fn(),getSnapshot:vi.fn(),read:vi.fn(),readPage:vi.fn(),clearLocalSession:vi.fn(),refreshSession:vi.fn()}}))
vi.mock('./api',()=>({adminApi:api}))
beforeEach(async()=>{vi.clearAllMocks();api.restoreSession.mockResolvedValue({displayName:'管理员',roles:['PLATFORM_SUPER_ADMIN']});api.getSnapshot.mockResolvedValue(await demoAdapter.getSnapshot());api.read.mockResolvedValue({items:[],has_more:false});api.readPage.mockResolvedValue({data:[],nextCursor:null})})
it.each(['sensors','gateways','batches','inspections','security','feeding','identity'])('%s页使用完整基地元数据选项，不附带设备批次数量统计',async page=>{
 window.history.replaceState({},'','/?workspace='+page)
 render(<App/>)
 await waitFor(()=>expect(api.getSnapshot).toHaveBeenCalledWith(expect.objectContaining({stationDetails:'management'})))
})
