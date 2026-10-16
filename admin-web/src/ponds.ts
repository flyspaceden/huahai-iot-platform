import type { CandidateWaterQuality } from './RemoteWaterQuality'

export type Boundary = {type:'Polygon';coordinates:number[][][]}
export type PondProfile = {water_type:'UNCONFIRMED'|'FRESH'|'BRACKISH';point_id:string|null}
export type PondObservation = {status:'WATER_OBSERVED'|'NOT_EFFECTIVELY_OBSERVED';observed_at:string;water_area_m2:number|null;screening_area_m2?:number;water_quality:CandidateWaterQuality|null;reason:string|null}
export type Pond = {pond_id:string;label:string;boundary:Boundary;verification:'CONFIRMED'|'UNVERIFIED';source:string;first_seen_at:string;last_observed_at:string|null;observation:PondObservation;superseded_by?:string;profile?:PondProfile}
export type PondSample = PondObservation & {dataset_id:string}
export type PondHistory = {dataset_id:string;pond_id:string;station_id:string;items:PondSample[];next_cursor:string|null;risk_notes:string[]}
export type PondStandardEvent = {event_id:string;checked_at:string;kind:string;status:string;readings:PondCheck['readings']}
export type PondCheck = {dataset_id:string;pond_id:string;station_id:string;checked_at:string;standard:string;source_url:string;profile:PondProfile;points:{point_id:string;name:string}[];readings:{metric_code:number;channel_id:string;status:string;value:number|null;unit:string;message:string;clause?:string;observed_at:string}[];message:string;background?:{fresh:boolean;latest:{checked_at:string;status:string}|null;events:PondStandardEvent[]}}

export function boundaryPath(boundary:Boundary,bbox:number[],size:number[]) {
  const [west,south,east,north]=bbox,[width,height]=size
  return boundary.coordinates.map(ring=>'M'+ring.map(p=>`${(p[0]-west)/(east-west)*width},${(north-p[1])/(north-south)*height}`).join(' L')+' Z').join(' ')
}

export function validPondDetail(value:{pond_catalog_version?:string;ponds?:Pond[];image_bbox_wgs84?:number[];boundary_version?:number;can_edit_boundaries?:boolean}) {
  if(value.pond_catalog_version===undefined)return true
  const box=value.image_bbox_wgs84
  return value.pond_catalog_version==='pond-catalog-v1' && Array.isArray(box) && box.length===4 && box.every(Number.isFinite) && box[0]<box[2] && box[1]<box[3]
    && Number.isInteger(value.boundary_version) && value.boundary_version!>=0 && typeof value.can_edit_boundaries==='boolean'
    && Array.isArray(value.ponds) && value.ponds.length<=2000 && new Set(value.ponds.map(p=>p.pond_id)).size===value.ponds.length
    && value.ponds.every(p=>typeof p.pond_id==='string' && /^[0-9a-f-]{36}$/.test(p.pond_id) && typeof p.label==='string'
      && ['CONFIRMED','UNVERIFIED'].includes(p.verification) && p.boundary?.type==='Polygon'
      && Array.isArray(p.boundary.coordinates) && p.boundary.coordinates.length>0 && p.boundary.coordinates.length<=16
      && p.boundary.coordinates.every(r=>Array.isArray(r)&&r.length>=4&&r.length<=1024&&r.every(point=>Array.isArray(point)&&point.length===2&&point.every(Number.isFinite)))
      && p.observation && ['WATER_OBSERVED','NOT_EFFECTIVELY_OBSERVED'].includes(p.observation.status)
      && Number.isFinite(Date.parse(p.observation.observed_at))
      && (p.observation.status==='NOT_EFFECTIVELY_OBSERVED' ? p.observation.water_area_m2===null&&p.observation.water_quality===null
        : typeof p.observation.water_area_m2==='number'&&Number.isFinite(p.observation.water_area_m2)&&p.observation.water_area_m2>0))
}

export function historyValue(sample:PondSample,metric:'area'|'chlorophyll'|'turbidity') {
  if(sample.status!=='WATER_OBSERVED')return null
  if(metric==='area')return sample.water_area_m2===null?null:sample.water_area_m2/(2000/3)
  const item=sample.water_quality?.[metric]
  return item && ['ESTIMATED','LOW_CONFIDENCE'].includes(item.status) && typeof item.value==='number' && Number.isFinite(item.value)
    ? item.value*(metric==='turbidity'?100:1) : null
}
