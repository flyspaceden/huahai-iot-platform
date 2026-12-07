import{fireEvent,render,screen,waitFor}from'@testing-library/react'
import{adminApi}from'./api'
import{AdminRequestError}from'./api/http'
import{useManagedCompanies}from'./useManagedCompanies'
vi.mock('./api',()=>({adminApi:{mode:'api',read:vi.fn()}}))
const row={organization_id:'o1',name:'甲公司',version:1,status:'ACTIVE',management_summary:{permission_owners:[{user_id:'u1',display_name:'负责人甲',identity_kind:'WECHAT'}],active_member_count:3,station_count:2,public_join_enabled:true}}
function Probe({enabled=true,query=''}:{enabled?:boolean;query?:string}){const value=useManagedCompanies(enabled,query,'','name','stable');return <><span>{value.denied?'无权读取':value.page?.items[0]?.management_summary.permission_owners[0]?.display_name??'未加载'}</span><button onClick={value.reload}>重读</button><button onClick={value.next}>下一页</button></>}
afterEach(()=>vi.restoreAllMocks())
it('公司概况成功后403清受限资料；取消管理资格立即隐藏旧摘要',async()=>{
 let deny=false;vi.spyOn(adminApi,'read').mockImplementation(async()=>{if(deny)throw new AdminRequestError('FORBIDDEN',undefined,'无权限',403);return {items:[row],next_cursor:null,has_more:false} as never})
 const {rerender}=render(<Probe/>);await screen.findByText('负责人甲');rerender(<Probe enabled={false}/>);expect(screen.queryByText('负责人甲')).not.toBeInTheDocument();rerender(<Probe/>);await screen.findByText('负责人甲');deny=true;fireEvent.click(screen.getByRole('button',{name:'重读'}));await screen.findByText('无权读取');expect(screen.queryByText('负责人甲')).not.toBeInTheDocument()
})
it('公司查询每次只取一页，下一页带游标，改搜索回到第一页',async()=>{
 const read=vi.spyOn(adminApi,'read').mockResolvedValue({items:[row],next_cursor:'next',has_more:true} as never)
 const {rerender}=render(<Probe/>);await screen.findByText('负责人甲');expect(read).toHaveBeenCalledTimes(1);fireEvent.click(screen.getByRole('button',{name:'下一页'}));await waitFor(()=>expect(read.mock.calls.at(-1)![0]).toContain('cursor=next'));rerender(<Probe query="示例"/>);await waitFor(()=>expect(read.mock.calls.at(-1)![0]).toContain('q=%E7%A4%BA%E4%BE%8B'));expect(read.mock.calls.at(-1)![0]).not.toContain('cursor=');expect(read.mock.calls.at(-1)![0]).toContain('management_summary=true')
})
it('失效游标回首页，畸形公司摘要作为读取失败而非可用数据',async()=>{
 let corrupt=false;const read=vi.spyOn(adminApi,'read').mockImplementation(async path=>{if(path.includes('cursor='))throw new AdminRequestError('CURSOR_INVALID',undefined,'分页已变化',409);return {items:corrupt?[{...row,management_summary:{...row.management_summary,permission_owners:[null],public_join_enabled:'false'}}]:[row],next_cursor:'expired',has_more:true} as never})
 render(<Probe/>);await screen.findByText('负责人甲');fireEvent.click(screen.getByRole('button',{name:'下一页'}));await waitFor(()=>expect(read.mock.calls.length).toBe(3));expect(read.mock.calls.at(-1)![0]).not.toContain('cursor=');corrupt=true;fireEvent.click(screen.getByRole('button',{name:'重读'}));await waitFor(()=>expect(screen.queryByText('负责人甲')).not.toBeInTheDocument());expect(screen.getByText('未加载')).toBeVisible()
})
