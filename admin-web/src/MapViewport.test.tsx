import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { useMapViewport } from './MapViewport'
beforeEach(()=>{vi.stubGlobal('PointerEvent',class extends MouseEvent{pointerId:number;pointerType:string;constructor(type:string,options:PointerEventInit={}){super(type,options);this.pointerId=options.pointerId??1;this.pointerType=options.pointerType??'mouse'}})})
afterEach(()=>vi.unstubAllGlobals())
function View({allowFullViewPan=false,onSelect=()=>{}}:{allowFullViewPan?:boolean;onSelect?:()=>void}){
 const view=useMapViewport(600,400,{allowFullViewPan})
 return <><svg ref={view.svg} {...view.pointerEvents} viewBox={view.viewBox} aria-label="测试地图" role="img"><g role="button" aria-label="基地点位" onClick={()=>{if(!view.gestured.current)onSelect()}}><circle cx="300" cy="200" r="10"/></g></svg><output aria-label="地图视窗">{view.viewBox}</output><button disabled={view.isDefault} onClick={view.reset}>返回全国</button><button onClick={()=>view.zoomBy(2)}>放大</button></>
}
function drag(slow=false){
 const map=screen.getByRole('img',{name:'测试地图'})
 fireEvent.pointerDown(map,{pointerId:1,clientX:300,clientY:200,button:0})
 if(slow){for(let x=301;x<=310;x++)fireEvent.pointerMove(map,{pointerId:1,clientX:x,clientY:200})}
 else fireEvent.pointerMove(map,{pointerId:1,clientX:400,clientY:250})
 fireEvent.pointerUp(map,{pointerId:1,clientX:slow?310:400,clientY:slow?200:250})
}
it('allows a national overview to pan before zooming and enables return-to-overview',()=>{
 render(<View allowFullViewPan/>);const initial=screen.getByLabelText('地图视窗').textContent
 expect(screen.getByRole('button',{name:'返回全国'})).toBeDisabled()
 drag();expect(screen.getByLabelText('地图视窗').textContent).not.toBe(initial)
 expect(screen.getByRole('button',{name:'返回全国'})).toBeEnabled()
 fireEvent.click(screen.getByRole('button',{name:'返回全国'}));expect(screen.getByLabelText('地图视窗')).toHaveTextContent(initial!)
})
it('recognizes cumulative slow mouse movement and keeps point clicks from firing after a drag',()=>{
 const selected=vi.fn();render(<View allowFullViewPan onSelect={selected}/>);const initial=screen.getByLabelText('地图视窗').textContent
 drag(true);expect(screen.getByLabelText('地图视窗').textContent).not.toBe(initial)
 fireEvent.click(screen.getByRole('button',{name:'基地点位'}));expect(selected).not.toHaveBeenCalled()
})
it('retains full-image boundaries for imagery callers and lets a zoomed image pan slowly',()=>{
 render(<View/>);const initial=screen.getByLabelText('地图视窗').textContent
 drag();expect(screen.getByLabelText('地图视窗').textContent).toBe(initial)
 fireEvent.click(screen.getByRole('button',{name:'放大'}));const zoomed=screen.getByLabelText('地图视窗').textContent
 drag(true);expect(screen.getByLabelText('地图视窗').textContent).not.toBe(zoomed)
})
