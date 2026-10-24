import { fireEvent,render,screen,within } from '@testing-library/react'
import { expect,it } from 'vitest'
import { ScreenPondLegacyAlerts } from './ScreenPondLegacyRecords'
import { parseScreenPondSnapshot } from './screenPondData'
import { pondCatalog,pondIds,pondSnapshot,pondLegacyAlert as historical } from './screenPond.fixtures'

it('旧未解除预警独立归档，不能伪装当前事件、跨塘来源或获得提醒资格',()=>{
 const value=pondSnapshot();value.legacy_alerts=[historical()];value.module_status.legacy_alerts='OK'
 expect(parseScreenPondSnapshot(value,pondCatalog(),pondIds.a)).toBe(value)
 expect(value.alerts).toHaveLength(1);expect(value.summary.active_alert_count).toBe(1)
 for(const patch of [{unit_id:pondIds.b},{organization_id:pondIds.baseB},{station_id:pondIds.baseB},
  {original_status:'ACTIVE'},{historical_only:false},{read_only:false},{notification_eligible:true},
  {control_eligible:true},{evaluation_state:'RUNNING'},{manifest_hash:'bad'},{original_resolved_at:undefined}]){
  expect(()=>parseScreenPondSnapshot({...value,legacy_alerts:[{...historical(),...patch}]},pondCatalog(),pondIds.a)).toThrow()
 }
 expect(()=>parseScreenPondSnapshot({...value,legacy_alerts:[historical(),historical()]},pondCatalog(),pondIds.a)).toThrow()
 expect(()=>parseScreenPondSnapshot({...value,module_status:{...value.module_status,legacy_alerts:'FORBIDDEN'}},pondCatalog(),pondIds.a)).toThrow()
})

it('历史默认收起并保留四种原状态，解除时间未知不编造恢复或新提醒',()=>{
 const statuses=['OPEN','ACKNOWLEDGED','RESOLVED','SUPPRESSED'] as const
 render(<ScreenPondLegacyAlerts rows={statuses.map((original_status,i)=>historical({
  alert_id:'b0000000-0000-4000-8000-'+String(i+1).padStart(12,'0'),original_status,
  source_type:i===0?'TEST_GENERATOR':null,
 }))} status="OK"/>)
 const region=screen.getByRole('region',{name:'历史预警'}),summary=within(region).getByText('历史预警（4条）')
 expect(summary.closest('details')).not.toHaveAttribute('open')
 fireEvent.click(summary)
 expect(summary.closest('details')).toHaveAttribute('open')
 for(const label of ['原系统未解除','原系统已确认，尚未解除','原系统已解除','原系统已抑制'])expect(within(region).getByText(label)).toBeVisible()
 expect(region).toHaveTextContent('原解除时间：时间未记录')
 expect(region).toHaveTextContent('仅供追溯，不延续提醒')
 expect(region).toHaveTextContent('合成测试数据');expect(region).toHaveTextContent('来源未记录')
 expect(region).not.toHaveTextContent('已恢复')
 expect(within(region).queryByRole('button',{name:/静音|关闭|处理|声音|试听/})).not.toBeInTheDocument()
})

it('历史分页及异常状态单独展示，不把无权或失败伪装为空历史',()=>{
 const rows=Array.from({length:5},(_,i)=>historical({alert_id:'b0000000-0000-4000-8000-'+String(i+1).padStart(12,'0')}))
 const view=render(<ScreenPondLegacyAlerts rows={rows} status="NEEDS_REVIEW"/>)
 fireEvent.click(screen.getByText('历史预警（5条）'))
 expect(screen.getByRole('status')).toHaveTextContent('历史归属待核对')
 fireEvent.click(screen.getByRole('button',{name:'下一页'}));expect(screen.getByText('2 / 2')).toBeVisible()
 view.rerender(<ScreenPondLegacyAlerts rows={[]} status="FORBIDDEN"/>);expect(screen.getByText('无权查看本塘这类资料')).toBeVisible()
 view.rerender(<ScreenPondLegacyAlerts rows={[]} status="UNAVAILABLE"/>);expect(screen.getByText('历史资料暂时无法读取')).toBeVisible()
 view.rerender(<ScreenPondLegacyAlerts rows={[]} status="NO_DATA"/>);expect(screen.queryByRole('region',{name:'历史预警'})).not.toBeInTheDocument()
})
