export const screeningLabel = '遥感估算、未实测校准'
export type WaterQualityPolicy = {
  version: string; label: string; pixel_m: number; shore_buffer_m: number;
  minimum_pixels: number; minimum_valid_fraction: number;
  chlorophyll_method: string; turbidity_method: string;
}
type ScreeningMetric = {status: 'ESTIMATED'|'DATA_INSUFFICIENT';value: number|null;valid_pixels: number;reason: string|null}
export type CandidateWaterQuality = {core_pixels: number;chlorophyll: ScreeningMetric;turbidity: ScreeningMetric}
type Feature = {area_m2: number;water_quality?: CandidateWaterQuality}

export default function RemoteWaterQuality({policy,feature,candidateCount}:{policy?:WaterQualityPolicy|null;feature?:Feature;candidateCount:number}) {
  const supported = policy?.version==='spectral-screen-v1' && policy.label===screeningLabel
    && policy.pixel_m===20 && policy.shore_buffer_m===20 && policy.minimum_pixels===9
    && policy.minimum_valid_fraction===.8 && policy.chlorophyll_method==='NDCI_B5_B4'
    && policy.turbidity_method==='RED_REFLECTANCE_PROXY'
  const quality = supported ? feature?.water_quality : undefined
  const core = quality && Number.isInteger(quality.core_pixels) && quality.core_pixels>=0
    && feature && quality.core_pixels<=feature.area_m2/400 ? quality.core_pixels : null
  return <section className="rs-water-quality" aria-label="水质遥感初筛"><h4>水质遥感初筛</h4><p className="rs-quality-label">{screeningLabel}</p>
    {!feature ? <p>{candidateCount ? '选择候选水面，查看叶绿素与浊度初筛。' : '数据不足：当前影像没有可初筛的候选水面。'}</p> : <>
      {(['chlorophyll','turbidity'] as const).map(key=>{
        const metric = quality?.[key]
        const count = metric && Number.isInteger(metric.valid_pixels) && metric.valid_pixels>=0
          && core!==null && metric.valid_pixels<=core ? metric.valid_pixels : null
        const number = metric?.value
        const validValue = typeof number==='number' && Number.isFinite(number)
          && (key==='chlorophyll' ? number>=-1&&number<=1 : number>=.0001&&number<=1)
        const enough = supported && core!==null && count!==null && count>=9 && count>=core*.8
          && metric?.status==='ESTIMATED' && metric.reason===null && validValue
        return <div className="rs-quality-metric" key={key} data-status={enough?'ESTIMATED':'DATA_INSUFFICIENT'}>
          <div><span>{key==='chlorophyll'?'叶绿素 a 初筛':'浊度初筛'}<small>{key==='chlorophyll'?'相关指数 NDCI（无量纲）':'相关红光反射率（非 NTU）'}</small></span><strong>{enough ? key==='chlorophyll' ? number!.toFixed(3) : (number!*100).toFixed(2)+'%' : '数据不足'}</strong></div>
          {!enough && <p>{core===null||count===null ? '当前影像尚无可用的该项初筛结果。' : core<9 ? `避开岸边后仅 ${core} 个内区像元，至少需要 9 个。` : `有效内区像元 ${count}/${core}，信号或覆盖不足。`}</p>}
          {enough && <small>有效内区水像元 {count} 个</small>}
        </div>
      })}
      <p className="rs-quality-note">用于影像当日的水色与藻量线索，浓度和水质正常／异常仍待实测验证。</p>
    </>}
  </section>
}
