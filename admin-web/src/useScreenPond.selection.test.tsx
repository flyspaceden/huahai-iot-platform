import {act,fireEvent,render,screen} from '@testing-library/react'
import {beforeEach,afterEach,expect,it,vi} from 'vitest'
import {useScreenPond} from './useScreenPond'
import {pondCatalog,pondCritical,pondIds,pondSnapshot} from './screenPond.fixtures'
import {rememberScreenPond,screenPondMemoKey} from './screenPondSelection'
const api=vi.hoisted(()=>({request:vi.fn()}));vi.mock('./api/http',()=>({request:api.request}))
const catalog=pondCatalog()
function Harness(){const p=useScreenPond({station:pondIds.base,permissionVersion:'v1',enabled:true});return <><span data-testid="selected">{p.selected}</span><select aria-label="塘" value={p.selected} onChange={e=>p.select(e.target.value)}><option value=""/>{p.catalog?.items.map(u=><option key={u.unit_id} value={u.unit_id}>{u.name}</option>)}</select><button onClick={p.refresh}>刷新目录</button></>}
beforeEach(()=>{vi.useFakeTimers();window.localStorage.clear();api.request.mockImplementation((path:string)=>path.endsWith('/ponds')?Promise.resolve(catalog):path.includes('critical')?Promise.resolve(pondCritical(new URLSearchParams(path.split('?')[1]).get('exclude_unit_id')??'')):Promise.resolve(pondSnapshot(path.split('/ponds/')[1].split('/')[0])))})
afterEach(()=>{vi.restoreAllMocks();vi.useRealTimers()})
it('本机记忆写入失败后，目录轮询仍保留当前手选塘',async()=>{
 const key=screenPondMemoKey(pondIds.viewer,pondIds.organization,pondIds.base);rememberScreenPond(window.localStorage,key,pondIds.b,catalog.items)
 render(<Harness/>);await act(async()=>{});expect(screen.getByTestId('selected')).toHaveTextContent(pondIds.b)
 vi.spyOn(Storage.prototype,'setItem').mockImplementation(()=>{throw new DOMException('storage unavailable','SecurityError')})
 fireEvent.change(screen.getByLabelText('塘'),{target:{value:pondIds.a}});await act(async()=>{});expect(screen.getByTestId('selected')).toHaveTextContent(pondIds.a)
 await act(async()=>vi.advanceTimersByTimeAsync(30000));expect(screen.getByTestId('selected')).toHaveTextContent(pondIds.a)
 fireEvent.click(screen.getByText('刷新目录'));await act(async()=>{});expect(screen.getByTestId('selected')).toHaveTextContent(pondIds.a)
})
