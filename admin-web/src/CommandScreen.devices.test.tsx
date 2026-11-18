import {fireEvent,render,screen,within} from '@testing-library/react'
import CommandScreen from './CommandScreen'
vi.mock('./WaterMonitor',()=>({useWaterMonitor:()=>({snapshot:null,error:'',refresh:vi.fn()})}))
vi.mock('./RemoteSensing',()=>({default:()=>null,useRemoteCatalog:()=>({items:[],jobs:[],status:'ready'})}))
vi.mock('./ScreenMap',()=>({default:()=>null}))
vi.mock('./ScreenTrend',()=>({default:()=>null}))
vi.mock('./ScreenLunarCalendar',()=>({default:()=>null}))
it.each(['FORBIDDEN','UNAVAILABLE','OK'])('传感器趋势详情不再显示设备状态栏目（%s）',status=>{
 render(<CommandScreen scope="base" title="设备反馈验收" stations={[]} selectedId="" data={{slug:'base',boot:{revision:{revision_id:'r'}},snapshot:{module_status:{devices:status},devices:[{name:'设备档案',gateway_id:'old',kind:'GATEWAY',online_status:'UNKNOWN'}]},metrics:[],channels:[]}} config={{modules:['metrics','devices']}}/>);
 fireEvent.click(screen.getByRole('button',{name:'全部指标与趋势'}))
 const modal=screen.getByRole('dialog')
 expect(within(modal).queryByText('设备状态')).not.toBeInTheDocument()
 expect(within(modal).queryByText('设备档案')).not.toBeInTheDocument()
 expect(within(modal).queryByText('状态未知')).not.toBeInTheDocument()
 expect(modal.querySelector('.telemetry-lower')).toHaveClass('telemetry-lower--solo')
})
