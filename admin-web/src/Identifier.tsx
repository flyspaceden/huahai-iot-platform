import {abbreviateIdentifier} from './identifierText'
import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import './identifier.css'
export type IdentifierProps={value:string;label?:string;className?:string;copyShort?:boolean}
export default function Identifier({value,label='编号',className='',copyShort=false}:IdentifierProps){
 const chars=Array.from(value),long=chars.length>=20,fullId=useId()
 const [expanded,setExpanded]=useState(false),[copying,setCopying]=useState(false),[feedback,setFeedback]=useState<{error:boolean;text:string}|null>(null),[position,setPosition]=useState<{left:number;top:number}|null>(null),[visibleValue,setVisibleValue]=useState(value)
 const anchor=useRef<HTMLSpanElement>(null),popover=useRef<HTMLSpanElement>(null),eye=useRef<HTMLButtonElement>(null),copyButton=useRef<HTMLButtonElement>(null),copyingRef=useRef(false),scope=useRef({value,generation:0,mounted:true})
 if(scope.current.value!==value){scope.current.value=value;scope.current.generation++}
 useEffect(()=>{scope.current.mounted=true;setVisibleValue(value);setExpanded(false);setFeedback(null);setCopying(false);copyingRef.current=false;return()=>{scope.current.mounted=false;scope.current.generation++}},[value])
 const visible=visibleValue===value&&(expanded||Boolean(feedback))
 useLayoutEffect(()=>{
  if(!visible||!anchor.current||!popover.current){setPosition(null);return}
  const rect=anchor.current.getBoundingClientRect(),box=popover.current.getBoundingClientRect(),gap=6
  const left=Math.max(12,Math.min(rect.left,window.innerWidth-box.width-12))
  const below=rect.bottom+gap,top=below+box.height<=window.innerHeight-12?below:Math.max(12,rect.top-box.height-gap)
  setPosition({left,top})
 },[visible,expanded,feedback,value])
 useEffect(()=>{
  if(!visible)return
  const close=()=>{setExpanded(false);setFeedback(null)}
  const outside=(event:PointerEvent)=>{if(event.target instanceof Node&&!anchor.current?.contains(event.target)&&!popover.current?.contains(event.target))close()}
  const escape=(event:KeyboardEvent)=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();close();(eye.current??copyButton.current)?.focus()}}
  const scroll=(event:Event)=>{if(event.target instanceof Node&&popover.current?.contains(event.target))return;close()}
  document.addEventListener('pointerdown',outside);window.addEventListener('keydown',escape,true);window.addEventListener('resize',close);document.addEventListener('scroll',scroll,true)
  return()=>{document.removeEventListener('pointerdown',outside);window.removeEventListener('keydown',escape,true);window.removeEventListener('resize',close);document.removeEventListener('scroll',scroll,true)}
 },[visible])
 useEffect(()=>{if(!feedback||feedback.error)return;const timer=setTimeout(()=>setFeedback(null),1800);return()=>clearTimeout(timer)},[feedback])
 useEffect(()=>{if(!position||!expanded||!feedback?.error)return;const full=popover.current?.querySelector<HTMLElement>('.identifier-full');if(full){full.focus({preventScroll:true});const selection=window.getSelection();const range=document.createRange();range.selectNodeContents(full);selection?.removeAllRanges();selection?.addRange(range)}},[position,expanded,feedback])
 async function copy(){
  if(copyingRef.current)return;const generation=scope.current.generation,current=()=>scope.current.mounted&&scope.current.generation===generation&&scope.current.value===value
  copyingRef.current=true;setCopying(true);setFeedback(null)
  try{
   if(!navigator.clipboard?.writeText){setExpanded(true);setFeedback({error:true,text:'当前环境不支持复制，请选取完整编号复制。'});return}
   await navigator.clipboard.writeText(value);if(current())setFeedback({error:false,text:'已复制完整编号'})
  }catch{if(current()){setExpanded(true);setFeedback({error:true,text:'复制未完成，请选取完整编号复制。'})}}
  finally{if(current()){copyingRef.current=false;setCopying(false)}}
 }
 if(!long&&!copyShort)return className.split(' ').includes('identifier-tools-only')?null:<>{value}</>
 return <span className={'identifier '+className} ref={anchor} onClick={event=>event.stopPropagation()}>
  <span className="identifier-line"><span className="identifier-value" title={value}>{abbreviateIdentifier(value)}</span>{(long||copyShort)&&<span className="identifier-actions">{long&&<>
   <button ref={eye} type="button" className="identifier-action" title={expanded?'收起完整编号':'查看完整编号'} aria-label={expanded?'收起完整编号':'查看完整编号'} aria-expanded={expanded} aria-controls={visible?fullId:undefined} aria-describedby={visible?fullId:undefined} onClick={()=>{setFeedback(null);setExpanded(open=>!open)}}><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg></button></>}
   <button ref={copyButton} type="button" className="identifier-action" title="复制完整编号" aria-label={copyShort?'复制'+label:'复制完整编号'} disabled={copying} aria-busy={copying} onClick={()=>{void copy()}}><svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/></svg></button>
  </span>}</span>
  {visible&&createPortal(<span ref={popover} id={fullId} className={'identifier-popover'+(anchor.current?.closest('.screens-shell')?' sc-portal appearance-'+(anchor.current.closest('.appearance-dark')?'dark':'light'):'')} style={{left:position?.left??12,top:position?.top??12,visibility:position?'visible':'hidden'}} onClick={event=>event.stopPropagation()}>{expanded&&<span className="identifier-full" aria-label={label+'全文'} tabIndex={0}>{value}</span>}{feedback&&<span className={'identifier-feedback'+(feedback.error?' identifier-feedback--error':'')} role={feedback.error?'alert':'status'}>{feedback.text}</span>}</span>,anchor.current?.closest('[role="dialog"]')??document.body)}
 </span>
}
