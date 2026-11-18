import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useState } from 'react'
import StationLocationPicker from './StationLocationPicker'
import StationAddressFields from './StationAddressFields'
import { addressRegionCode, gcjToWgs, loadRegionMap, pointInRegion, wgsToGcj } from './stationLocation'
const region = (code: number) => ({ features: [{ properties: { adcode: code, name: '江城区', center: [111.968909,21.859182] }, geometry: { type:'Polygon',coordinates:[[[111,21],[113,21],[113,23],[111,23],[111,21]]] } }] })
const response = (value: unknown) => ({ ok:true, text:async()=>JSON.stringify(value) })
afterEach(()=>{vi.restoreAllMocks();vi.unstubAllGlobals()})
it('matches saved short area names and municipality district codes',()=>{
 expect(addressRegionCode({province:'广东',city:'阳江',district:'江城区'})).toBe('441702')
 expect(addressRegionCode({province:'重庆市',city:'重庆市',district:'巫山县'})).toBe('500237')
 expect(addressRegionCode({province:'not an area'})).toBe('')
})
it('keeps map/storage coordinate systems consistent and leaves overseas coordinates unchanged',()=>{
 expect(wgsToGcj([116.404,39.915])[0]).toBeCloseTo(116.41024449916938,8)
 expect(wgsToGcj([116.404,39.915])[1]).toBeCloseTo(39.91640428150164,8)
 const restored=gcjToWgs(wgsToGcj([111.9,21.73]))
 expect(restored[0]).toBeCloseTo(111.9,6);expect(restored[1]).toBeCloseTo(21.73,6)
 expect(wgsToGcj([-71.31,42.63])).toEqual([-71.31,42.63])
})
it('rejects points in holes and accepts separate polygons',()=>{
 const geometry={type:'Polygon' as const,coordinates:[[[0,0],[10,0],[10,10],[0,10],[0,0]],[[4,4],[6,4],[6,6],[4,6],[4,4]]] as [number,number][][]}
 expect(pointInRegion([5,5],geometry)).toBe(false);expect(pointInRegion([1,1],geometry)).toBe(true)
})
it('requests only public region codes without credentials or referrers and rejects another region response',async()=>{
 const read=vi.fn().mockResolvedValue(response(region(441702)));vi.stubGlobal('fetch',read)
 await loadRegionMap('441702',new AbortController().signal)
 expect(read).toHaveBeenCalledWith('https://geo.datav.aliyun.com/areas_v3/bound/441702.json',expect.objectContaining({ credentials:'omit',redirect:'error',referrerPolicy:'no-referrer',signal:expect.any(AbortSignal) }))
 read.mockResolvedValue(response(region(441704)))
 await expect(loadRegionMap('441702',new AbortController().signal)).rejects.toThrow('REGION_INVALID')
})
it('rejects failed, oversized, and invalid region requests without choosing a position',async()=>{
 const read=vi.fn().mockResolvedValue({ok:false});vi.stubGlobal('fetch',read)
 await expect(loadRegionMap('441702',new AbortController().signal)).rejects.toThrow('REGION_UNAVAILABLE')
 read.mockResolvedValue({ok:true,text:async()=> ' '.repeat(2_000_001)})
 await expect(loadRegionMap('441702',new AbortController().signal)).rejects.toThrow('REGION_TOO_LARGE')
 await expect(loadRegionMap('../bad',new AbortController().signal)).rejects.toThrow('INVALID_REGION_CODE')
 expect(read).toHaveBeenCalledTimes(2)
})
it('records coordinates after a region-point choice without numeric inputs and supports keyboard adjustment',async()=>{
 vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(region(441702))))
 const changes=vi.fn()
 function View(){const [value,setValue]=useState({province:'广东省',city:'阳江市',district:'江城区',latitude:'',longitude:''});return <StationLocationPicker value={value} onChange={point=>{changes(point);setValue(v=>({...v,...point}))}}/>}
 render(<View/>);fireEvent.click(await screen.findByRole('button',{name:'使用区域定位（待核验）'}))
 expect(screen.getByText('已选位置 · 待核验')).toBeInTheDocument();expect(document.querySelector('input[type="number"]')).toBeNull()
 const before=changes.mock.calls[0][0]
 fireEvent.keyDown(screen.getByRole('application',{name:'点击选择基地位置'}),{key:'ArrowRight'})
 expect(Number(changes.mock.calls[1][0].longitude)).toBeGreaterThan(Number(before.longitude))
})
it('does not reveal an old region after switching while a request is pending',async()=>{
 let deliver:(value:unknown)=>void=()=>{}
 vi.stubGlobal('fetch',vi.fn().mockImplementationOnce(()=>new Promise(resolve=>{deliver=resolve})).mockResolvedValueOnce(response(region(441704))))
 const view=render(<StationLocationPicker value={{province:'广东省',city:'阳江市',district:'江城区'}} onChange={()=>{}}/>)
 view.rerender(<StationLocationPicker value={{province:'广东省',city:'阳江市',district:'阳东区'}} onChange={()=>{}}/>)
 await screen.findByRole('application',{name:'点击选择基地位置'})
 await act(async()=>{deliver(response(region(441702)));await Promise.resolve()})
 expect(screen.getAllByRole('application')).toHaveLength(1)
})
it('times out and retries without newer AbortSignal static helpers',async()=>{
 vi.useFakeTimers();vi.stubGlobal('AbortSignal',undefined)
 try {
  const read=vi.fn().mockImplementationOnce((_url,options)=>new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(options.signal.reason),{once:true}))).mockResolvedValueOnce(response(region(441702)))
  vi.stubGlobal('fetch',read)
  render(<StationLocationPicker value={{province:'广东省',city:'阳江市',district:'江城区'}} onChange={()=>{}}/>)
  await act(async()=>{await vi.advanceTimersByTimeAsync(8_000)})
  expect(screen.getByRole('alert')).toHaveTextContent('区域图暂时无法读取')
  await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'重新读取区域图'}))})
  expect(screen.getByRole('application',{name:'点击选择基地位置'})).toBeInTheDocument()
  expect(read).toHaveBeenCalledTimes(2)
 } finally {vi.useRealTimers()}
})
it('adjusts a bounded monitoring range with keyboard and sliders without moving the location, and hides company confirmation',async()=>{
 const {defaultMonitoring}=await import('./remoteMonitoring')
 vi.stubGlobal('fetch',vi.fn().mockResolvedValue(response(region(441702))))
 const changes=vi.fn(),positions=vi.fn()
 function View(){const [monitoring,setMonitoring]=useState({...defaultMonitoring(111.9,21.73),ownership_status:'CONFIRMED' as const});return <StationLocationPicker value={{province:'广东省',city:'阳江市',district:'江城区',longitude:'111.9',latitude:'21.73'}} monitoring={monitoring} onChange={positions} onMonitoringChange={next=>{changes(next);setMonitoring(next as typeof monitoring)}}/>}
 render(<View/>);await screen.findByRole('application',{name:'点击选择基地位置'})
 expect(screen.queryByRole('checkbox',{name:'已核实此范围归属本基地'})).not.toBeInTheDocument()
 fireEvent.change(screen.getByRole('slider',{name:'监测范围宽度（公里）'}),{target:{value:'3'}})
 expect(changes.mock.lastCall?.[0].ownership_status).toBe('UNCONFIRMED')
 const before=changes.mock.lastCall?.[0].bbox_wgs84[0]
 fireEvent.keyDown(screen.getByRole('button',{name:/移动遥感监测范围/}),{key:'ArrowRight'})
 expect(changes.mock.lastCall?.[0].bbox_wgs84[0]).toBeGreaterThan(before);expect(positions).not.toHaveBeenCalled()
 const range=JSON.stringify(changes.mock.lastCall?.[0])
 for(const control of screen.getAllByRole('button',{name:/移动遥感监测范围|调整监测范围.*角/}))fireEvent.keyDown(control,{key:'Enter'})
 expect(positions).not.toHaveBeenCalled();expect(JSON.stringify(changes.mock.lastCall?.[0])).toBe(range)
})

it('地址和定位长说明默认收起，展开保留原精度边界说明且不改字段或坐标',()=>{
 const address=vi.fn(),manual=vi.fn(),position=vi.fn();render(<><StationAddressFields value={{}} onChange={address} manual={false} onManualChange={manual}/><StationLocationPicker value={{}} onChange={position}/></>);
 const addressText='省市区为参考选项；行政区有调整时可手动补充现行地址。选好地址后，可在下方地图确认位置，无需填写坐标。',locationText='行政区示意图不含道路和门牌。可以先使用区域定位，之后核验实际基地位置；详细地址用于描述基地，不能据此判定基地边界。';const addressNote=screen.getByText(addressText),locationNote=screen.getByText(locationText);expect(addressNote).not.toBeVisible();expect(locationNote).not.toBeVisible();expect(screen.getByText('选好地址后，在下方地图确认位置。')).toBeVisible();expect(screen.getByText('尚未选定位置')).toBeVisible();expect(screen.getAllByRole('combobox')).toHaveLength(3);expect(screen.getByLabelText('详细地址')).toBeVisible();fireEvent.click(screen.getByText('地址说明',{selector:'summary'}));fireEvent.click(screen.getByText('定位说明',{selector:'summary'}));expect(addressNote).toBeVisible();expect(locationNote).toBeVisible();expect(address).not.toHaveBeenCalled();expect(manual).not.toHaveBeenCalled();expect(position).not.toHaveBeenCalled()
})
