import {render,screen,within} from '@testing-library/react'
import {expect,it} from 'vitest'
import RemoteWaterQuality,{type WaterQualityPolicy,type CandidateWaterQuality} from './RemoteWaterQuality'
const policy:WaterQualityPolicy={version:'spectral-screen-v1',label:'遥感估算、未实测校准',pixel_m:20,shore_buffer_m:20,minimum_pixels:9,minimum_valid_fraction:.8,chlorophyll_method:'NDCI_B5_B4',turbidity_method:'RED_REFLECTANCE_PROXY'}
const quality:CandidateWaterQuality={core_pixels:25,chlorophyll:{status:'ESTIMATED',value:0,valid_pixels:25,reason:null},turbidity:{status:'ESTIMATED',value:.02,valid_pixels:25,reason:null}}
it('displays uncalibrated spectral proxies including zero index, without claiming concentrations or normal water',()=>{
 render(<RemoteWaterQuality policy={policy} feature={{area_m2:19600,water_quality:quality}} candidateCount={1}/>)
 const section=screen.getByRole('region',{name:'水质遥感初筛'})
 expect(within(section).getByText('遥感估算、未实测校准')).toBeVisible()
 expect(within(section).getByText('0.000')).toBeVisible();expect(within(section).getByText('2.00%')).toBeVisible()
 expect(within(section).getByText('相关红光反射率（非 NTU）')).toBeVisible()
})
it('shows insufficient data and a pixel reason for a small candidate',()=>{
 const missing={status:'DATA_INSUFFICIENT' as const,value:null,valid_pixels:0,reason:'CORE_PIXELS_INSUFFICIENT'}
 render(<RemoteWaterQuality policy={policy} feature={{area_m2:4400,water_quality:{core_pixels:0,chlorophyll:missing,turbidity:missing}}} candidateCount={1}/>)
 expect(screen.getAllByText('数据不足')).toHaveLength(2)
 expect(screen.getAllByText('避开岸边后仅 0 个内区像元，至少需要 9 个。')).toHaveLength(2)
})
it('does not fabricate estimates for legacy responses or malformed values',()=>{
 const view=render(<RemoteWaterQuality feature={{area_m2:4400}} candidateCount={1}/>)
 expect(screen.getAllByText('数据不足')).toHaveLength(2)
 view.rerender(<RemoteWaterQuality policy={policy} feature={{area_m2:19600,water_quality:{...quality,chlorophyll:{...quality.chlorophyll,value:Infinity},turbidity:{...quality.turbidity,valid_pixels:1000}}}} candidateCount={1}/>)
 expect(screen.getAllByText('数据不足')).toHaveLength(2)
 expect(screen.queryByText('Infinity')).not.toBeInTheDocument()
})
it('shows a selection prompt instead of another pond result',()=>{
 const view=render(<RemoteWaterQuality policy={policy} feature={{area_m2:19600,water_quality:quality}} candidateCount={1}/>)
 view.rerender(<RemoteWaterQuality policy={policy} candidateCount={1}/>)
 expect(screen.queryByText('2.00%')).not.toBeInTheDocument();expect(screen.getByText('选择候选水面，查看叶绿素与浊度初筛。')).toBeVisible()
})
