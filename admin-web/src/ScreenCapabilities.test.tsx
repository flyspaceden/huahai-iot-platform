import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import ScreenCapabilities from './ScreenCapabilities'

it('lights only categories backed by authorized station observations', () => {
  const recent = new Date(Date.now() - 120000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41301, value: 28.7, unit: '℃', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41302, value: 99.5, unit: '%VWC', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41206, value: 0, quality: 'BAD', observed_at: recent },
  ]} metrics={[{ code: 41301, name: '土壤温度', unit: '℃' }, { code: 41302, name: '土壤湿度', unit: '%VWC' }]} />)
  expect(screen.getByRole('group', { name: '十类感知能力' }).querySelectorAll('button')).toHaveLength(10)
  expect(document.querySelector('.screen-capabilities-intro')).toHaveTextContent('十类感知方向 · 当前 1 类有可展示数据')
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveAttribute('data-active', 'true')
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveTextContent('2 近 1 小时 · 0 较早')
  expect(screen.getByRole('button', { name: /水体/ })).toHaveAttribute('data-active', 'false')
  expect(screen.getByText('28.7 ℃')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: /声纳/ }))
  expect(screen.getByText('当前没有可展示的观测，不使用演示值补齐。')).toBeInTheDocument()
  expect(screen.queryByText('尾/m³')).not.toBeInTheDocument()
})

it('氨氮、亚硝酸盐只按真实数据点亮，没有数据时不亮', () => {
  const recent = new Date(Date.now() - 120000).toISOString()
  const { rerender } = render(<ScreenCapabilities observations={[]} />)
  for (const name of [/^氨氮/, /^亚硝酸盐/]) {
    expect(screen.getByRole('button', { name })).toHaveAttribute('data-active', 'false')
    expect(screen.getByRole('button', { name })).toHaveTextContent('暂无观测')
  }
  expect(document.querySelector('.screen-capabilities-intro')).toHaveTextContent('当前 0 类有可展示数据')
  rerender(<ScreenCapabilities observations={[{ metric_code: 41207, value: 0.12, unit: 'mg/L', observed_at: recent, source_type: 'DEVICE', quality: 'GOOD' }]} metrics={[{ code: 41207, name: '氨氮', unit: 'mg/L' }]} />)
  expect(screen.getByRole('button', { name: /^氨氮/ })).toHaveAttribute('data-active', 'true')
  expect(screen.getByRole('button', { name: /^氨氮/ })).toHaveTextContent('1 近 1 小时 · 0 较早')
  expect(screen.getByRole('button', { name: /^亚硝酸盐/ })).toHaveAttribute('data-active', 'false')
})

it('土壤写出氮磷钾；现场探头的氮磷钾标参考值，七项明细全列', () => {
  const recent = new Date(Date.now() - 120000).toISOString()
  const soil = (metric_code: number, metric_name: string, value_text: string, source_type = 'DEVICE') => ({ metric_code, metric_name, value_text, unit: '', observed_at: recent, source_type, quality: 'GOOD' })
  const { rerender } = render(<ScreenCapabilities observations={[soil(41301, '土壤温度', '23'), soil(41302, '土壤湿度', '30'), soil(41303, '土壤电导率', '0.3'), soil(41304, '土壤pH', '5.7'), soil(41307, '速效氮', '6'), soil(41308, '速效磷', '10'), soil(41309, '速效钾', '25')]} metrics={[{ code: 41307, name: '速效氮', unit: 'mg/kg' }]} />)
  expect(screen.getByRole('button', { name: /^土/ })).toHaveTextContent('温度 · 湿度 · EC · pH · 氮 · 磷 · 钾')
  expect(document.querySelectorAll('.screen-capability-detail li')).toHaveLength(7)
  for (const name of ['氮（参考值）', '磷（参考值）', '钾（参考值）']) expect(screen.getByText(name)).toBeInTheDocument()
  expect(screen.queryByText('速效氮')).not.toBeInTheDocument()
  rerender(<ScreenCapabilities observations={[soil(41307, '速效氮', '85', 'TEST_GENERATOR')]} />)
  expect(screen.getByText('速效氮')).toBeInTheDocument()
})

it('还没选塘口或地块时提示先选，不写成读取故障', () => {
  render(<ScreenCapabilities observations={[]} unavailableReason="请选择地块查看数据" />)
  expect(screen.getByRole('button', { name: /^土/ })).toHaveTextContent('请先选择地块')
  expect(screen.getByRole('button', { name: /^氨氮/ })).toHaveTextContent('请先选择地块')
  expect(screen.queryByText('读取暂不可用')).not.toBeInTheDocument()
  expect(document.querySelector('.screen-capabilities-intro')).not.toHaveTextContent('0 类')
})

it('没权限、没加入大屏时写明原因，不说成没有数据；气象可以单独不可看', () => {
  const { rerender } = render(<ScreenCapabilities observations={[]} status="FORBIDDEN" />)
  expect(screen.getByRole('button', { name: /^土壤/ })).toHaveTextContent('当前无权查看')
  expect(screen.getByRole('button', { name: /^声纳/ })).toHaveTextContent('暂无观测')
  expect(document.querySelector('.screen-capabilities-intro')).not.toHaveTextContent('0 类')
  const soil = { metric_code: 41302, value_text: '21.7', unit: '%VWC', observed_at: new Date(Date.now() - 60000).toISOString(), source_type: 'DEVICE', quality: 'GOOD' }
  rerender(<ScreenCapabilities observations={[soil]} status="OK" weatherStatus="NOT_PUBLISHED" />)
  expect(screen.getByRole('button', { name: /^土壤/ })).toHaveAttribute('data-active', 'true')
  for (const name of [/^空气/, /^气象/]) expect(screen.getByRole('button', { name })).toHaveTextContent('未加入大屏')
  expect(screen.getByRole('button', { name: /^氨氮/ })).toHaveTextContent('暂无观测')
})

it('气象五项全列出；雨量有中断时不写质量良好', () => {
  const at = new Date(Date.now() - 60000).toISOString()
  render(<ScreenCapabilities observations={[41103, 41104, 41105, 41115, 41117].map(metric_code => ({ metric_code, metric_name: '项' + metric_code, value_text: '1', observed_at: at, source_type: 'DEVICE', quality: 'GOOD', incomplete: metric_code === 41117 }))} />)
  fireEvent.click(screen.getByRole('button', { name: /^气象/ }))
  expect(document.querySelectorAll('.screen-capability-detail li')).toHaveLength(5)
  expect(screen.getByText('项41117').closest('li')).toHaveTextContent('数据有中断，实际可能更多')
  expect(screen.getByText('项41117').closest('li')).not.toHaveTextContent('质量标记良好')
})

it('shows device-reported salinity and TDS as water ppm without substituting EC or lighting missing values', () => {
  const recent = new Date().toISOString()
  const metrics = [{ code: 41210, name: '水体盐度', unit: 'ppm' }, { code: 41211, name: '总溶解固体（TDS）', unit: 'ppm' }]
  const { rerender } = render(<ScreenCapabilities metrics={metrics} observations={[]} />)
  expect(screen.getByRole('button', { name: /水体/ })).toHaveTextContent('TDS')
  expect(screen.getByRole('button', { name: /水体/ })).toHaveAttribute('data-active', 'false')
  rerender(<ScreenCapabilities metrics={metrics} observations={[
    { metric_code: 41210, value: 223, unit: 'ppm', observed_at: recent, source_type: 'TEST_GENERATOR', quality: 'SUSPECT' },
    { metric_code: 41211, value: 245, unit: 'ppm', observed_at: recent, source_type: 'TEST_GENERATOR', quality: 'SUSPECT' },
  ]} />)
  fireEvent.click(screen.getByRole('button', { name: /水体/ }))
  expect(screen.getByText('223 ppm')).toBeInTheDocument()
  expect(screen.getByText('245 ppm')).toBeInTheDocument()
  expect(screen.getByText('总溶解固体（TDS）')).toBeInTheDocument()
  expect(screen.queryByText('244 ppm')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: /水体/ })).toHaveTextContent('仅测试观测')
})

it('distinguishes old and test-only readings from recent device coverage', () => {
  const old = new Date(Date.now() - 3 * 3600000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41301, value: 28.5, observed_at: old, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41206, value: 6.2, observed_at: old, source_type: 'TEST_GENERATOR', quality: 'GOOD' },
  ]} />)
  expect(screen.getByRole('button', { name: /土壤/ })).toHaveTextContent('0 近 1 小时 · 1 较早')
  expect(screen.getByRole('button', { name: /水体/ })).toHaveTextContent('仅测试观测')
})

it('shows weather coverage and authorized readings without creating an installed-device claim', () => {
  const recent = new Date(Date.now() - 30000).toISOString()
  render(<ScreenCapabilities observations={[
    { metric_code: 41104, value: 12.5, unit: 'm/s', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41103, value: 1013, unit: 'hPa', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41117, value: 1.2, unit: 'mm', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
    { metric_code: 41115, value: 90, unit: '°', observed_at: recent, source_type: 'DEVICE', quality: 'SUSPECT' },
  ]} metrics={[{ code: 41104, name: '风速', unit: 'm/s' }, { code: 41103, name: '大气压力', unit: 'hPa' },
    { code: 41117, name: '雨量', unit: 'mm' }, { code: 41115, name: '风向', unit: '°' }]} />)
  const weather = screen.getByRole('button', { name: /气象/ })
  expect(weather).toHaveAttribute('data-active', 'true')
  expect(weather).toHaveTextContent('4 近 1 小时')
  fireEvent.click(weather)
  expect(screen.getByRole('heading', { name: '气象感知' })).toBeInTheDocument()
  expect(screen.getByText('12.5 m/s')).toBeInTheDocument()
  expect(screen.getByText('1013 hPa')).toBeInTheDocument()
  expect(screen.getByText('1.2 mm')).toBeInTheDocument()
  expect(screen.getByText('90 °')).toBeInTheDocument()
  expect(screen.getByText(/不代表对应设备已安装或通过标定/)).toBeInTheDocument()
})

it('does not light weather with missing, invalidated or bad readings', () => {
  render(<ScreenCapabilities observations={[
    { metric_code: 41104, value: 3, quality: 'BAD' },
    { metric_code: 41103, value: 1013, invalidated: true, quality: 'GOOD' },
    { metric_code: 41117, value: null, quality: 'MISSING' },
  ]} />)
  const weather = screen.getByRole('button', { name: /气象/ })
  expect(weather).toHaveAttribute('data-active', 'false')
  fireEvent.click(weather)
  expect(screen.getByText('当前没有可展示的观测，不使用演示值补齐。')).toBeInTheDocument()
})

it('shows one verification state before sensing is confirmed, including faster remote metadata', () => {
  render(<ScreenCapabilities loading observations={[{metric_code:41301,value:20}]} remote={{dataset_id:'r',version:'1',name:'样区',station_id:'a',association:'TEMPORARY',ownership_status:'UNCONFIRMED',observed_at:'2026-10-10T00:00:00Z',source:'Sentinel-2',analysis_pixel_m:20,valid_area_pct:90,candidate_count:1,water_area_m2:400,water_area_mu:.6,bbox_wgs84:[111,21,112,22],image_size:[100,100],conclusions:[],credit:'Copernicus'}}/>)
  expect(screen.getByRole('group',{name:'十类感知能力'})).toHaveAttribute('aria-busy','true')
  // 还没核验完，一类都不亮
  expect(document.querySelectorAll('.screen-capability-card[data-active=true]')).toHaveLength(0)
  expect(document.querySelectorAll('.screen-capability-card em')).toHaveLength(10)
  expect([...document.querySelectorAll('.screen-capability-card em')].map(node=>node.textContent)).toEqual(Array(10).fill('读取中'))
  expect(screen.getByText(/正在核验本站感知状态/)).toBeInTheDocument()
  expect(screen.queryByText('真实遥感已接入')).not.toBeInTheDocument()
})

it('opens the selected capability readings in compact view and can reopen after the user collapses them', () => {
  render(<ScreenCapabilities compact observations={[
    {metric_code:41301,value:28.5,unit:'℃',quality:'SUSPECT',source_type:'DEVICE',observed_at:'2026-10-14T12:00:00Z'},
    {metric_code:41206,value:6.2,unit:'mg/L',quality:'SUSPECT',source_type:'DEVICE',observed_at:'2026-10-14T12:00:00Z'},
  ]} metrics={[{code:41301,name:'土壤温度',unit:'℃'},{code:41206,name:'溶解氧',unit:'mg/L'}]}/>)
  expect(screen.getByText('28.5 ℃')).not.toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:/^水体/}))
  expect(screen.getByRole('heading',{name:'水体感知'})).toBeVisible()
  expect(screen.getByText('6.2 mg/L')).toBeVisible()
  expect(screen.getByText(/10\/14 20:00（北京）.*现场设备/)).toBeVisible()
  fireEvent.click(document.querySelector('.screen-capability-detail summary')!)
  expect(screen.getByText('6.2 mg/L')).not.toBeVisible()
  fireEvent.click(screen.getByRole('button',{name:/^土壤/}))
  expect(screen.getByText('28.5 ℃')).toBeVisible()
  expect(screen.queryByText('6.2 mg/L')).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button',{name:/^声纳/}))
  expect(screen.getByText('当前没有可展示的观测，不使用演示值补齐。')).toBeVisible()
})
