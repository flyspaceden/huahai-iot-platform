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

const nativePolicy:WaterQualityPolicy={version:'spectral-screen-v2',label:'遥感估算、未实测校准',analysis_pixel_m:20,minimum_pixels:9,minimum_low_confidence_pixels:3,minimum_valid_fraction:.8,chlorophyll_pixel_m:20,chlorophyll_shore_buffer_m:20,turbidity_pixel_m:10,turbidity_shore_buffer_m:10,turbidity_mask:'NATIVE_NDWI_NDVI_WITHIN_CANDIDATE',chlorophyll_method:'NDCI_B5_B4',turbidity_method:'RED_REFLECTANCE_PROXY'}
const nativeQuality:CandidateWaterQuality={chlorophyll:{core_pixels:4,status:'LOW_CONFIDENCE',value:.2,valid_pixels:4,reason:'FEW_VALID_PIXELS'},turbidity:{core_pixels:12,status:'ESTIMATED',value:.03,valid_pixels:12,reason:null}}
it('shows independent twenty and ten metre samples with explicit low confidence',()=>{
 render(<RemoteWaterQuality policy={nativePolicy} feature={{area_m2:19600,water_quality:nativeQuality}} candidateCount={1}/>)
 expect(screen.getByText('低可信初筛')).toBeVisible();expect(screen.getByText('少样本结果，仅供参考。')).toBeVisible()
 expect(screen.getByText('20 米网格 · 有效内区水像元 4 个')).toBeVisible();expect(screen.getByText('10 米网格 · 有效内区水像元 12 个')).toBeVisible()
 expect(screen.getByText('0.200')).toBeVisible();expect(screen.getByText('3.00%')).toBeVisible()
 expect(document.querySelector('[data-status=LOW_CONFIDENCE]')).not.toBeNull()
})
it.each([0,2,3,8,9])('enforces v2 sample boundary %s',count=>{
 const status=count<3?'DATA_INSUFFICIENT':count<9?'LOW_CONFIDENCE':'ESTIMATED'
 const reason=count<3?'CORE_PIXELS_INSUFFICIENT':count<9?'FEW_VALID_PIXELS':null
 const metric={core_pixels:count,status,valid_pixels:count,reason} as CandidateWaterQuality['chlorophyll']
 render(<RemoteWaterQuality policy={nativePolicy} feature={{area_m2:19600,water_quality:{chlorophyll:{...metric,value:count<3?null:0},turbidity:{...metric,value:count<3?null:.02}}}} candidateCount={1}/>)
 if(count<3){expect(screen.getAllByText('数据不足')).toHaveLength(2);expect(screen.queryByText('低可信初筛')).not.toBeInTheDocument()}
 else{expect(screen.getByText('0.000')).toBeVisible();expect(screen.getByText('2.00%')).toBeVisible();expect(screen.queryAllByText('低可信初筛')).toHaveLength(count<9?2:0)}
})
it.each([
 {...nativeQuality.chlorophyll,status:'ESTIMATED',reason:null},
 {...nativeQuality.chlorophyll,core_pixels:9,valid_pixels:9},
 {...nativeQuality.chlorophyll,core_pixels:20,valid_pixels:8},
 {...nativeQuality.chlorophyll,core_pixels:undefined},
 {...nativeQuality.chlorophyll,value:NaN}
])('does not promote a malformed v2 grade or insufficient coverage',metric=>{
 render(<RemoteWaterQuality policy={nativePolicy} feature={{area_m2:19600,water_quality:{...nativeQuality,chlorophyll:metric as CandidateWaterQuality['chlorophyll']}}} candidateCount={1}/>)
 expect(screen.getByText('数据不足')).toBeVisible();expect(screen.queryByText('低可信初筛')).not.toBeInTheDocument()
})
it('clears the v2 low confidence value when changing to an insufficient candidate',()=>{
 const view=render(<RemoteWaterQuality policy={nativePolicy} feature={{area_m2:19600,water_quality:nativeQuality}} candidateCount={2}/>)
 const missing={core_pixels:0,status:'DATA_INSUFFICIENT' as const,value:null,valid_pixels:0,reason:'CORE_PIXELS_INSUFFICIENT'}
 view.rerender(<RemoteWaterQuality policy={nativePolicy} feature={{area_m2:4400,water_quality:{chlorophyll:missing,turbidity:missing}}} candidateCount={2}/>)
 expect(screen.queryByText('低可信初筛')).not.toBeInTheDocument();expect(screen.queryByText('0.200')).not.toBeInTheDocument();expect(screen.getAllByText('数据不足')).toHaveLength(2)
})
