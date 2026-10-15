export const screeningLabel = '遥感估算、未实测校准'
export type WaterQualityPolicy = {
  version: string; label: string; minimum_pixels: number; minimum_valid_fraction: number;
  chlorophyll_method: string; turbidity_method: string;
  pixel_m?: number; shore_buffer_m?: number; analysis_pixel_m?: number;
  minimum_low_confidence_pixels?: number;
  chlorophyll_pixel_m?: number; chlorophyll_shore_buffer_m?: number;
  turbidity_pixel_m?: number; turbidity_shore_buffer_m?: number; turbidity_mask?: string;
}
type ScreeningMetric = {core_pixels?: number;status: 'ESTIMATED'|'LOW_CONFIDENCE'|'DATA_INSUFFICIENT';value: number|null;valid_pixels: number;reason: string|null}
export type CandidateWaterQuality = {core_pixels?: number;chlorophyll: ScreeningMetric;turbidity: ScreeningMetric}
type Feature = {area_m2: number;water_quality?: CandidateWaterQuality}

export default function RemoteWaterQuality({policy,feature,candidateCount}:{policy?:WaterQualityPolicy|null;feature?:Feature;candidateCount:number}) {
  const legacy = policy?.version==='spectral-screen-v1'
  const supported = policy?.label===screeningLabel && policy.minimum_pixels===9
    && policy.minimum_valid_fraction===.8 && policy.chlorophyll_method==='NDCI_B5_B4'
    && policy.turbidity_method==='RED_REFLECTANCE_PROXY'
    && (legacy ? policy.pixel_m===20 && policy.shore_buffer_m===20
      : policy.version==='spectral-screen-v2' && policy.analysis_pixel_m===20
        && policy.minimum_low_confidence_pixels===3 && policy.chlorophyll_pixel_m===20
        && policy.chlorophyll_shore_buffer_m===20 && policy.turbidity_pixel_m===10
        && policy.turbidity_shore_buffer_m===10 && policy.turbidity_mask==='NATIVE_NDWI_NDVI_WITHIN_CANDIDATE')
  const quality = supported ? feature?.water_quality : undefined
  const minimum = legacy ? 9 : 3
  return <section className="rs-water-quality" aria-label="水质遥感初筛" aria-live="polite"><h4>水质遥感初筛</h4><p className="rs-quality-label">{screeningLabel}</p>
    {!feature ? <p>{candidateCount ? '选择候选水面，查看叶绿素与浊度初筛。' : '数据不足：当前影像没有可初筛的候选水面。'}</p> : <>
      {(['chlorophyll','turbidity'] as const).map(key=>{
        const metric = quality?.[key]
        const pixel = legacy || key==='chlorophyll' ? 20 : 10
        const rawCore = legacy ? quality?.core_pixels : metric?.core_pixels
        const core = typeof rawCore==='number' && Number.isInteger(rawCore) && rawCore>=0
          && rawCore<=feature.area_m2/(pixel*pixel) ? rawCore : null
        const count = metric && Number.isInteger(metric.valid_pixels) && metric.valid_pixels>=0
          && core!==null && metric.valid_pixels<=core ? metric.valid_pixels : null
        const number = metric?.value
        const validValue = typeof number==='number' && Number.isFinite(number)
          && (key==='chlorophyll' ? number>=-1&&number<=1 : number>=.0001&&number<=1)
        const low = !legacy && count!==null && count>=3 && count<9
          && metric?.status==='LOW_CONFIDENCE' && metric.reason==='FEW_VALID_PIXELS'
        const declared = count!==null && count>=9 && metric?.status==='ESTIMATED' && metric.reason===null || low
        const enough = supported && core!==null && count!==null && count>=minimum && count>=core*.8 && validValue && declared
        return <div className="rs-quality-metric" key={key} data-status={enough ? low?'LOW_CONFIDENCE':'ESTIMATED' : 'DATA_INSUFFICIENT'}>
          <div><span>{key==='chlorophyll'?'叶绿素 a 初筛':'浊度初筛'}<small>{key==='chlorophyll'?'相关指数 NDCI（无量纲）':'相关红光反射率（非 NTU）'}</small>{enough&&low&&<small className="rs-low-confidence">低可信初筛</small>}</span><strong>{enough ? key==='chlorophyll' ? number!.toFixed(3) : (number!*100).toFixed(2)+'%' : '数据不足'}</strong></div>
          {!enough && <p>{core===null||count===null ? '当前影像尚无可用的该项初筛结果。' : core<minimum ? `避开岸边后仅 ${core} 个内区像元，至少需要 ${minimum} 个。` : `有效内区像元 ${count}/${core}，信号或覆盖不足。`}</p>}
          {enough && <small>{pixel} 米网格 · 有效内区水像元 {count} 个</small>}
          {enough&&low&&<p>少样本结果，仅供参考。</p>}
        </div>
      })}
      <p className="rs-quality-note">用于影像当日的水色与藻量线索，浓度和水质正常／异常仍待实测验证。</p>
    </>}
  </section>
}
