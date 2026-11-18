import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import {adminApi} from './api'
import SensorOnboardingWorkspace from './SensorOnboardingWorkspace'
import {sensorFlowFixture} from './test/sensor-flow-fixture'
const original={...adminApi}
beforeEach(()=>sessionStorage.clear())
afterEach(()=>{Object.assign(adminApi,original);sessionStorage.clear()})
it('下一步禁用时显示当前缺项，填写完成后消失且不自动下发',async()=>{
 const f=sensorFlowFixture(true);Object.assign(adminApi,f.api)
 render(<SensorOnboardingWorkspace {...f.props}/> )
 const select=await screen.findByLabelText('探头型号')
 expect(screen.getByText('先选择探头型号')).toBeVisible()
 await waitFor(()=>expect(select.querySelectorAll('option').length).toBeGreaterThan(1))
 const option=select.querySelectorAll('option')[1] as HTMLOptionElement
 fireEvent.change(select,{target:{value:option.value}})
 expect(screen.getByText('请选择安装测点')).toBeVisible()
 fireEvent.change(screen.getByLabelText('安装测点'),{target:{value:'qa-point'}})
 expect(screen.getByText('请填写探头实际地址（1–247）')).toBeVisible()
 fireEvent.change(screen.getByLabelText('探头实际地址'),{target:{value:'7'}})
 expect(screen.getByRole('button',{name:'下一步：检查连接'})).toBeEnabled()
 expect(screen.queryByText('先选择探头型号')).not.toBeInTheDocument()
 expect(f.log.filter(call=>call.method!=='GET')).toHaveLength(0)
})
