// 公司大屏选中地块时的画面（样稿 ②）：顶部地块名、种植基地、测试数据角标、数据时间；
// 左栏：土壤实时读数（探头）四格 → 气象站实时读数（七项，站上带二氧化碳时八项）→ 土壤养分（氮磷钾）化验值卡片 → 同基地各地块一览；
// 右栏：基地地图（沿用塘口大屏的地图面板）→ 预警与处置（沿用塘口大屏的预警块）。
// 用户 12-08 定：气象挪到左栏，1440×900 下右栏地图有足够高度、本地块预警不点开也能看到（塘口画面不动）。
// 只读；没有施肥建议。数据缺失写“无数据”“还没有化验数据”“本基地没有配气象站”，不显示 0。
// 2026-12-19 用户定：探头和气象站各格都能点开看走势，和塘口的走势图一样（FieldTrendPanel）。
// 2026-12-24 用户定：氮磷钾卡片也能点开，看历次化验值（ScreenNutrientTrend）。
import { useState, type ReactNode } from 'react'
import ScreenTrend from './ScreenTrend'
import type { ScreenPondFrame } from './screenPondData'
import type { PlatformMetric } from './PlatformTelemetry'
import { when } from './insurerScreen/InsurerPondPanel'
import { agoText, observedTile } from './insurerScreen/WeatherObserved'
import { toneOf, unitText } from './insurerScreen/model'
import { screenAlertPlace, screenAlertStateLabel } from './CommandScreenPanels'
import type { PondAlert } from './pondAlertTypes'
import { gradeShort, NUTRIENT_CODES, nutrientConclusion, type BaseFieldValue, type FieldReading, type NutrientCode, type ScreenFieldSnapshot } from './screenFieldData'
import './screen-field.css'

const GRADE_OF: Record<string, number> = { 丰富: 1, 较丰富: 2, 中等: 3, 偏低: 4, 缺乏: 5, 极缺: 6 }
/** 分级颜色沿用保险大屏氮磷钾卡片的映射（model.toneOf）。 */
const toneOfShort = (short: string) => toneOf(GRADE_OF[short] ?? null)

/** 整块不可看时的提示；OK 或没给状态时返回空串。 */
function blockMessage(status: string | undefined, what: string): string {
  if (status === 'DISABLED') return `本基地大屏未启用${what}栏目`
  if (status === 'FORBIDDEN') return `当前无权查看${what}`
  if (status === 'NOT_PUBLISHED') return `${what}尚未加入大屏配置`
  if (status === 'UNAVAILABLE') return `${what}暂时读不到，稍后自动重试`
  return ''
}

function Block({ title, tag, children, className = '' }: { title: string; tag?: string; children: ReactNode; className?: string }) {
  return <section className={'command-panel sf-block ' + className} aria-label={title}>
    <header><h2>{title}</h2>{tag && <span className="sf-tag">{tag}</span>}</header>
    <div className="sf-body">{children}</div>
  </section>
}

function readingTile(item: FieldReading, now: number) {
  if (item.state === 'NOT_PUBLISHED') return { value: '—', unit: '', note: '尚未加入大屏配置', empty: true }
  const empty = item.state === 'NO_DATA' || item.value_text === null || item.value_text === ''
  return { value: empty ? '无数据' : item.value_text!, unit: empty ? '' : unitText(item.unit), note: !empty && item.state === 'STALE' ? agoText(item.observed_at, now) : '', empty }
}

/** 读数格子：能看走势时是按钮，点开走势窗口。 */
function Tile({ open, empty, children, label, tone = '' }: { open?: () => void; empty: boolean; children: ReactNode; label: string; tone?: string }) {
  const className = (empty ? 'sf-tile is-empty' : 'sf-tile') + (open ? ' sf-tile--open' : '') + tone
  return open ? <button type="button" className={className} aria-label={'查看' + label + '走势'} onClick={open}>{children}</button>
    : <div className={className}>{children}</div>
}

// 能点开看走势的探头读数：加入了大屏的；氮磷钾参考值为 0 时快照当作没有数据，这时不给点（走势会画成一条 0 线）
const REFERENCE_CODES = [41307, 41308, 41309]
function trendable(item: FieldReading) {
  return item.state !== 'NOT_PUBLISHED' && !(REFERENCE_CODES.includes(item.code) && item.state === 'NO_DATA')
}

function Readings({ field, pending, onOpenTrend }: { field: ScreenFieldSnapshot | null; pending: string; onOpenTrend?: (focus: string) => void }) {
  const message = field ? blockMessage(field.module_status.readings, '土壤读数') : ''
  const now = Date.now()
  return <Block title="土壤实时读数（探头）" className="sf-readings">
    {!field ? <p className="command-empty" role="status">{pending}</p>
      : message ? <p className="command-empty">{message}</p>
      : !field.readings.length ? <p className="command-empty">这块地还没有读数</p>
      : <div className="sf-tiles sf-tiles--four">{field.readings.map(item => {
        const tile = readingTile(item, now)
        return <Tile key={item.code} empty={tile.empty} label={item.label} open={onOpenTrend && trendable(item) ? () => onOpenTrend('metric:' + item.code) : undefined}>
          <small>{item.label}</small>
          <span className="sf-value"><b>{tile.value}</b>{tile.unit && <small>{tile.unit}</small>}</span>
          {tile.note && <small className={item.state === 'STALE' ? 'sf-note is-stale' : 'sf-note'}>{tile.note}</small>}
        </Tile>
      })}</div>}
  </Block>
}

export const dataName = (code: NutrientCode) => ({ N: '碱解氮', P: '有效磷', K: '速效钾' })[code]

function Nutrients({ field, pending, onOpenReport, onOpenTrend }: { field: ScreenFieldSnapshot | null; pending: string; onOpenReport: (documentId: string) => void; onOpenTrend?: (focus: string) => void }) {
  const data = field?.nutrients
  const message = field ? blockMessage(field.module_status.nutrients, '化验数据') : ''
  const conclusion = data?.available ? nutrientConclusion(data.items) : ''
  const date = data?.sampled_on ? `采样日期 ${data.sampled_on}${data.stale ? '（已超过一年）' : ''}` : '采样日期未填'
  return <Block title="土壤养分（氮磷钾）" tag="化验值" className="sf-nutrients">
    {!field ? <p className="command-empty" role="status">{pending}</p>
      : message ? <p className="command-empty">{message}</p>
      : !data?.available ? <p className="command-empty">还没有化验数据</p>
      : <>
        <div className="sf-nutrients-meta">
          <small>{[date, data.institution].filter(Boolean).join(' · ')}</small>
          {data.document_id && <button type="button" className="sf-link" onClick={() => onOpenReport(data.document_id!)}>查看化验单</button>}
        </div>
        <div className="sf-tiles sf-tiles--three">{NUTRIENT_CODES.map(code => {
          const item = data.items.find(entry => entry.code === code)
          const value = item?.value_text ?? ''
          const short = item && value ? gradeShort(item) : ''
          const tone = value ? toneOf(item?.grade ?? GRADE_OF[short] ?? null) : 'muted'
          const open = onOpenTrend && data.trend?.some(sample => sample[code]) ? () => onOpenTrend('nutrient:' + code) : undefined
          return <Tile key={code} empty={false} tone={` sf-nutrient is-${tone}`} label={dataName(code)} open={open}>
            <small>{item?.name || dataName(code)}</small>
            <span className="sf-value"><b>{value || '未化验'}</b>{value && unitText(item?.unit) && <small>{unitText(item?.unit)}</small>}</span>
            {short ? <span className="sf-grade"><i aria-hidden="true" />{short}</span> : <span className="sf-grade is-none">—</span>}
            {value && item?.range_text && <small className="sf-note">{item.range_text}</small>}
          </Tile>
        })}</div>
        {conclusion && <p className="sf-conclusion"><b>结论：</b>{conclusion}</p>}
      </>}
  </Block>
}

export function BaseValue({ value }: { value: BaseFieldValue }) {
  if (!value) return <span className="sf-none">未化验</span>
  return <span className="sf-cell">{value.value_text}<span className={`sf-chip is-${toneOfShort(value.grade_short)}`}>{value.grade_short}</span></span>
}

function BaseFields({ field, pending }: { field: ScreenFieldSnapshot | null; pending: string }) {
  return <Block title="同基地各地块一览（化验值，mg/kg）" className="sf-base-fields">
    {!field ? <p className="command-empty" role="status">{pending}</p>
      : field.module_status.nutrients === 'FORBIDDEN' ? <p className="command-empty">当前无权查看化验数据</p>
      : !field.base_fields.length ? <p className="command-empty">本基地暂无可显示的地块</p>
      : <div className="sf-table-wrap"><table className="sf-table">
        <thead><tr><th scope="col">地块</th><th scope="col">碱解氮</th><th scope="col">有效磷</th><th scope="col">速效钾</th></tr></thead>
        <tbody>{field.base_fields.map(row => <tr key={row.unit_id} className={row.selected ? 'is-selected' : undefined} aria-current={row.selected || undefined}>
          <th scope="row">{row.name}{row.crop_name && <small>{row.crop_name}</small>}</th>
          <td><BaseValue value={row.N} /></td><td><BaseValue value={row.P} /></td><td><BaseValue value={row.K} /></td>
        </tr>)}</tbody>
      </table></div>}
    {field && field.base_fields_more > 0 && <small className="sf-more">另有 {field.base_fields_more} 块未列出</small>}
  </Block>
}

// 用户 12-08 定：地块画面雨量写“24 小时雨量”（只改这里的显示；后端 RAIN_LABEL 和其他页面仍是“近 24 小时雨量”）
export const FIELD_RAIN_LABEL = '24 小时雨量'
function weatherLabel(item: { code: string; label: string }) {
  return item.code === 'rain_24h' ? FIELD_RAIN_LABEL : item.label
}

function Weather({ field, pending, onOpenTrend }: { field: ScreenFieldSnapshot | null; pending: string; onOpenTrend?: (focus: string) => void }) {
  const weather = field?.weather
  // 基地根本没配气象站时，“未加入大屏配置”不如直接说没配
  const status = field?.module_status.weather
  const message = field && !(status === 'NOT_PUBLISHED' && weather && !weather.configured) ? blockMessage(status, '气象站读数') : ''
  const now = Date.now()
  return <Block title="气象站实时读数" className="sf-weather">
    {!field || !weather ? <p className="command-empty" role="status">{pending}</p>
      : message ? <p className="command-empty">{message}</p>
      : weather.error ? <p className="command-empty">气象站读数暂时读不到，稍后自动重试</p>
      : !weather.configured ? <p className="command-empty">本基地没有配气象站</p>
      : !weather.items.length ? <p className="command-empty">气象站还没有读数</p>
      : <div className={'sf-tiles sf-tiles--weather' + (weather.items.length > 7 ? ' sf-tiles--weather-more' : '')}>{weather.items.map(item => {
        const tile = observedTile(item, now)
        return <Tile key={item.code} empty={tile.empty} label={weatherLabel(item)} open={onOpenTrend ? () => onOpenTrend('weather:' + item.code) : undefined}>
          <small title={weatherLabel(item)}>{weatherLabel(item)}</small>
          <span className="sf-value"><b>{tile.value}</b>{tile.unit && <small>{tile.unit}</small>}</span>
          {tile.note && <small className={item.state === 'STALE' ? 'sf-note is-stale' : 'sf-note'} title={tile.note}>{tile.note}</small>}
        </Tile>
      })}</div>}
  </Block>
}

export default function ScreenFieldView({ field, unitName, stationName, testOnly, message, map, alerts, onOpenReport, onOpenTrend }: {
  field: ScreenFieldSnapshot | null; unitName: string; stationName: string; testOnly: boolean; message: string
  map: ReactNode; alerts: ReactNode; onOpenReport: (documentId: string) => void; onOpenTrend?: (focus: string) => void
}) {
  // 还没读到时各块写同一句加载 / 出错提示
  const pending = message || '正在读取本地块数据…'
  const crop = field?.crop?.name
  return <div className="sf-view" aria-label="地块画面">
    <header className="sf-head">
      <h2>{field?.name || unitName}</h2>
      <span>种植基地 {field?.station_name || stationName}</span>
      {crop && <span>作物 {crop}</span>}
      {testOnly && <span className="sf-badge">测试数据</span>}
      <span className="sf-time">数据时间 {field ? when(field.as_of) : '—'}</span>
    </header>
    <div className="sf-grid">
      <div className="sf-column">
        <Readings field={field} pending={pending} onOpenTrend={onOpenTrend} />
        <Weather field={field} pending={pending} onOpenTrend={onOpenTrend} />
        <Nutrients field={field} pending={pending} onOpenReport={onOpenReport} onOpenTrend={onOpenTrend} />
        <BaseFields field={field} pending={pending} />
      </div>
      <div className="sf-column">
        {map}
        {alerts}
      </div>
    </div>
  </div>
}

function AlertRows({ rows }: { rows: PondAlert[] }) {
  return <ul className="sf-alert-list">{rows.map(row => {
    const place = screenAlertPlace(row), name = (row as { title?: string }).title || row.type_label || '预警'
    return <li key={row.alert_id} data-critical={row.severity === 'CRITICAL'}>
      <b>{place && !name.includes(place) ? place + ' · ' : ''}{name}</b>
      <small> · {screenAlertStateLabel(row as { display_state?: unknown; handling?: unknown })}{row.severity === 'CRITICAL' ? ' · 严重' : ''} · 开始 {when(row.triggered_at)}</small>
      {row.message && <p>{row.message}</p>}
    </li>
  })}</ul>
}

/** “查看全部预警与处置”：这块地的预警（含本基地天气预警）和本基地其他位置的严重预警，只读列表。 */
export function FieldAlertDetails({ field, others, message, othersMessage }: { field: ScreenFieldSnapshot | null; others: PondAlert[]; message: string; othersMessage: string }) {
  const status = field?.alerts.module_status
  const own = field?.alerts.items ?? []
  return <div className="sf-alert-details">
    <section aria-label="本地块预警">
      <h3>本地块预警（含本基地天气预警）</h3>
      {!field ? <p className="command-empty" role="status">{message || '正在读取本地块数据…'}</p>
        : status === 'DISABLED' ? <p className="command-empty">本基地预警栏目未启用</p>
        : status === 'FORBIDDEN' ? <p className="command-empty">当前无权查看本地块预警</p>
        : !own.length ? <p className="command-empty">当前没有进行中的预警</p>
        : <AlertRows rows={own} />}
      {field?.alerts.has_more && <small>只显示最近的 {own.length} 条</small>}
    </section>
    <section aria-label="本基地其他严重预警">
      <h3>本基地其他严重预警</h3>
      {others.length ? <AlertRows rows={others} /> : <p className="command-empty">{othersMessage}</p>}
    </section>
  </div>
}

// 基地气象站各项的指标编码：走势窗口里这些探头通道不再单列（已作为“气象站”来源列出）
const WEATHER_METRICS = [41101, 41102, 41103, 41104, 41105, 41107, 41115, 41117]

/** 地块读数走势窗口：上面一排读数（点哪格看哪格），下面是和塘口同一张走势图。 */
export function FieldTrendPanel({ field, focus, onFocus, frame, unitId, onScopeChanged, slug, revision, hours, metrics }: {
  field: ScreenFieldSnapshot | null; focus?: string; onFocus: (focus: string) => void
  frame: ScreenPondFrame; unitId: string; onScopeChanged?: (fingerprint: string) => void
  slug: string; revision?: string; hours: number; metrics: PlatformMetric[]
}) {
  const now = Date.now()
  const [tick, setTick] = useState(0)
  const readings = field && field.module_status.readings === 'OK' ? field.readings.filter(trendable) : []
  const weather = field?.weather && field.module_status.weather === 'OK' && field.weather.configured ? field.weather.items : []
  const tiles = [
    ...readings.map(item => ({ key: 'metric:' + item.code, label: item.label, ...readingTile(item, now) })),
    ...weather.map(item => ({ key: 'weather:' + item.code, label: weatherLabel(item), ...observedTile(item, now) })),
  ]
  return <div className="sf-trend">
    {tiles.length > 0 && <div className="sf-trend-tiles" role="group" aria-label="选择读数">{tiles.map(tile =>
      <button key={tile.key} type="button" className={'sf-tile sf-tile--open' + (tile.empty ? ' is-empty' : '')} aria-pressed={tile.key === focus} onClick={() => { onFocus(tile.key); setTick(value => value + 1) }}>
        <small title={tile.label}>{tile.label}</small>
        <span className="sf-value"><b>{tile.value}</b>{tile.unit && <small>{tile.unit}</small>}</span>
      </button>)}</div>}
    <ScreenTrend screenPond={{ frame, unit_id: unitId, onScopeChanged }} slug={slug} revision={revision} hours={hours} observations={[]} metrics={metrics}
      focus={focus} focusTick={tick} onFocusChange={onFocus} weather={{ items: weather.map(item => ({ code: item.code, label: item.code === 'rain_24h' ? '分段雨量' : weatherLabel(item), unit: item.code === 'wind_dir' ? '°' : item.unit })), excludeMetrics: WEATHER_METRICS }} compact />
  </div>
}
