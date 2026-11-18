import {fireEvent,render,screen,within} from '@testing-library/react'
import CommandScreen from './CommandScreen'
vi.mock('./WaterMonitor',()=>({useWaterMonitor:()=>({snapshot:null,error:'',refresh:vi.fn()})}))
vi.mock('./RemoteSensing',()=>({default:()=>null,useRemoteCatalog:()=>({items:[],jobs:[],status:'ready'})}))
vi.mock('./ScreenMap',()=>({default:()=>null}))
vi.mock('./ScreenTrend',()=>({default:()=>null}))
vi.mock('./ScreenLunarCalendar',()=>({default:()=>null}))
it.each([['FORBIDDEN','当前无权查看此栏目'],['UNAVAILABLE','数据暂不可用，请稍后重试'],['OK','当前没有可展示设备']])('设备栏目%s不能把无权或失败显示为空设备',async(status,copy)=>{
 render(<CommandScreen scope="base" title="设备反馈验收" stations={[]} selectedId="" data={{slug:'base',boot:{revision:{revision_id:'r'}},snapshot:{module_status:{devices:status},devices:status==='FORBIDDEN'?[{name:'已撤权旧设备',gateway_id:'old',kind:'GATEWAY'}]:[]},metrics:[],channels:[]}} config={{modules:['metrics','devices']}}/>);
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}));const modal=screen.getByRole('dialog');expect(within(modal).getByText(copy)).toBeVisible();expect(within(modal).queryByText('已撤权旧设备')).not.toBeInTheDocument();if(status!=='OK')expect(within(modal).queryByText('当前没有可展示设备')).not.toBeInTheDocument()
})
