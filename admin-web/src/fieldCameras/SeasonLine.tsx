// 照片墙上面的“整季变化”：物候期、花量、挂果三条横条共用一条日期轴。没有结论的日子留空，不连过去。
import { useEffect, useMemo, useState, type KeyboardEvent, type PointerEvent } from 'react'
import { ErrorState, Loading, Pill, Segmented, Select } from '../design'
import { cameraError, type Amount, type CameraApi, type CameraSeason, type Phenology, type SeasonVote } from './api'
import { AMOUNTS, AMOUNT_LABEL, PHENOLOGY_LABEL } from './aiText'

const DAY_MS = 86_400_000
const dayIndex = (day: string) => Math.round(Date.parse(day + 'T00:00:00Z') / DAY_MS)
const dayText = (index: number) => new Date(index * DAY_MS).toISOString().slice(0, 10)
const RANGES = [{ value: '90', label: '近 90 天' }, { value: '365', label: '近一年' }]
/** 一天的结论，整块地和单棵树统一成这一种；text 是标题旁边那句。 */
type Reading<T> = { values: T[]; text: string } | null
type Point = { at: number; panorama: boolean; phenology: Reading<Phenology>; flower: Reading<Amount>; fruit: Reading<Amount> }

function vote<T extends string>(value: SeasonVote<T> | null, label: Record<T, string>, panorama: boolean): Reading<T> {
  if (!value?.values.length) return null
  const names = value.values.map(item => label[item]).join('、')
  return { values: value.values, text: `${names}（${value.total} ${panorama ? '个视角' : '棵'}里 ${value.count} ${panorama ? '个' : '棵'}）` }
}
const single = <T extends string>(value: T | null, label: Record<T, string>): Reading<T> => value && value !== 'UNKNOWN' ? { values: [value], text: label[value] } : null

function toPoints(season: CameraSeason, treeId: string): Point[] {
  const tree = season.trees.find(item => item.tree_id === treeId)
  const points = tree
    ? tree.days.map(day => ({ at: dayIndex(day.day), panorama: false, phenology: single(day.phenology, PHENOLOGY_LABEL), flower: single(day.flower, AMOUNT_LABEL), fruit: single(day.fruit, AMOUNT_LABEL) }))
    : season.field.map(day => {
      const panorama = day.basis === 'PANORAMA'
      return { at: dayIndex(day.day), panorama, phenology: vote(day.phenology, PHENOLOGY_LABEL, panorama), flower: vote(day.flower, AMOUNT_LABEL, panorama), fruit: vote(day.fruit, AMOUNT_LABEL, panorama) }
    })
  return points.sort((a, b) => a.at - b.at)
}

type Run<T> = { from: number; to: number; values: T[] }
/** 把结论相同的日子并成一段。gaps=false：隔了没有结论的日子就断开；true：只看结论有没有变，用来写阶段名字。 */
function toRuns<T extends string>(points: Point[], read: (point: Point) => Reading<T>, gaps: boolean): Run<T>[] {
  const runs: Run<T>[] = []
  for (const point of points) {
    const values = read(point)?.values, last = runs.at(-1)
    if (!values) continue
    if (last && last.values.join() === values.join() && (gaps || point.at === last.to + 1)) last.to = point.at
    else runs.push({ from: point.at, to: point.at, values })
  }
  return runs
}
const span = (run: Run<string>) => run.from === run.to ? dayText(run.from) : `${dayText(run.from)} 至 ${dayText(run.to)}`

type Axis = { start: number; days: number; width: number }
const percent = (axis: Axis, at: number) => `${(at - axis.start) / axis.days * 100}%`

/** 物候期：有结论的日子画实条，阶段名字写在条上面；写不下的名字连日期列在条下面。 */
function PhenologyTrack({ points, axis }: { points: Point[]; axis: Axis }) {
  // 阶段按全部日子分，再截到看得见的范围：从范围之前就开始的阶段，列出来的才是真正开始的日期
  const stages = toRuns(points, point => point.phenology, true).filter(run => run.to >= axis.start).map(run => ({ ...run, left: Math.max(run.from, axis.start) }))
  const name = (run: Run<Phenology>) => run.values.map(value => PHENOLOGY_LABEL[value]).join('、')
  // 字号 12px，按每个字 12px 算；还没量到宽度时先都写出来
  const fits = (run: typeof stages[number], index: number) => !axis.width || ((stages[index + 1]?.left ?? axis.start + axis.days) - run.left) / axis.days * axis.width >= name(run).length * 12 + 6
  const hidden = stages.filter((run, index) => !fits(run, index))
  return <>
    <div className="field-cameras-season-plot" data-kind="stage">
      {stages.map((run, index) => <span key={run.from} className="field-cameras-season-stage" style={{ left: percent(axis, run.left) }}>{fits(run, index) && name(run)}</span>)}
      {toRuns(points.filter(point => point.at >= axis.start), point => point.phenology, false).map(run => <i key={run.from} style={{ left: percent(axis, run.from), width: `${(run.to - run.from + 1) / axis.days * 100}%` }} />)}
    </div>
    {hidden.length > 0 && <ul className="field-cameras-season-names" aria-hidden="true">{hidden.map(run => <li key={run.from}>{name(run)} {dayText(run.from).slice(5)}</li>)}</ul>}
  </>
}

/** 花量、挂果：无、少、中、多的阶梯线。只有挨着的两天才连起来；并列的那天几档都画。 */
function AmountTrack({ points, read, axis }: { points: Point[]; read: (point: Point) => Reading<Amount>; axis: Axis }) {
  const y = (value: Amount) => AMOUNTS.length - 1 - AMOUNTS.indexOf(value)
  let path = '', previous: { at: number; y: number } | null = null
  for (const point of points) {
    const levels = read(point)?.values.map(y)
    if (!levels?.length) continue
    const x = point.at - axis.start
    if (previous?.at === point.at - 1) path += `M${x} ${previous.y}V${levels[0]}`
    if (levels.length > 1) path += `M${x} ${Math.min(...levels)}V${Math.max(...levels)}`
    for (const level of levels) path += `M${x} ${level}H${x + 1}`
    previous = { at: point.at, y: levels[0] }
  }
  return <div className="field-cameras-season-plot" data-kind="amount">
    {AMOUNTS.map(value => <span key={value} className="field-cameras-season-level" aria-hidden="true" style={{ top: `${y(value) / (AMOUNTS.length - 1) * 100}%` }}>{AMOUNT_LABEL[value]}</span>)}
    <svg viewBox={`0 0 ${axis.days} ${AMOUNTS.length - 1}`} preserveAspectRatio="none" aria-hidden="true"><path d={path} vectorEffect="non-scaling-stroke" /></svg>
  </div>
}

/** 每月 1 号一个刻度；放不下时隔几个月写一个。 */
function monthTicks(axis: Axis) {
  const width = axis.width || 600, every = Math.max(1, Math.ceil(40 / (width / axis.days * 30)))
  const ticks: { at: number; label: string }[] = []
  for (let at = axis.start; at < axis.start + axis.days; at += 1) {
    const [, month, day] = dayText(at).split('-').map(Number)
    if (day === 1 && (month - 1) % every === 0 && (axis.start + axis.days - at) / axis.days * width >= 30) ticks.push({ at, label: `${month}月` })
  }
  return ticks
}

function SeasonChart({ season, points, range, current }: { season: CameraSeason; points: Point[]; range: number; current: Point | undefined }) {
  const [plot, setPlot] = useState<HTMLDivElement | null>(null), [width, setWidth] = useState(0), [picked, setPicked] = useState<number | null>(null)
  useEffect(() => {
    if (!plot || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width))
    observer.observe(plot)
    return () => observer.disconnect()
  }, [plot])
  const end = dayIndex(season.to), start = Math.max(dayIndex(season.from), end - range + 1)
  const axis: Axis = { start, days: end - start + 1, width }
  const shown = points.filter(point => point.at >= start && point.at <= end)
  // 指着哪天就看哪天；没指着时是当前
  const at = picked != null && picked >= start && picked <= end ? picked : current?.at ?? null
  const point = shown.find(item => item.at === at)
  const rows = [
    { key: 'phenology', label: '物候期', text: point?.phenology?.text, runs: toRuns(shown, item => item.phenology, false).map(run => `${span(run)} ${run.values.map(value => PHENOLOGY_LABEL[value]).join('、')}`) },
    { key: 'flower', label: '花量', text: point?.flower?.text, runs: toRuns(shown, item => item.flower, false).map(run => `${span(run)} ${run.values.map(value => AMOUNT_LABEL[value]).join('、')}`) },
    { key: 'fruit', label: '挂果', text: point?.fruit?.text, runs: toRuns(shown, item => item.fruit, false).map(run => `${span(run)} ${run.values.map(value => AMOUNT_LABEL[value]).join('、')}`) },
  ]
  const pick = (event: PointerEvent<HTMLDivElement>) => {
    if (!plot) return
    const box = plot.getBoundingClientRect()
    if (box.width) setPicked(start + Math.min(axis.days - 1, Math.max(0, Math.floor((event.clientX - box.left) / box.width * axis.days))))
  }
  const move = (event: KeyboardEvent) => {
    const target = event.key === 'Home' ? shown[0] : event.key === 'End' ? shown.at(-1)
      : event.key === 'ArrowLeft' ? shown.filter(item => item.at < (at ?? end + 1)).at(-1) : event.key === 'ArrowRight' ? shown.find(item => item.at > (at ?? end)) : undefined
    if (!['Home', 'End', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return
    event.preventDefault()
    if (target) setPicked(target.at)
  }
  const valueText = rows.flatMap(row => row.text ? [`${row.label}${row.text}`] : []).join('，') || '还没有结论'
  return <div className="field-cameras-season-chart" onPointerMove={pick} onPointerDown={pick} onPointerLeave={event => { if (event.pointerType === 'mouse') setPicked(null) }}>
    <p className="field-cameras-season-day">{at != null ? dayText(at) : '最近 7 天还没有结论'}{point?.panorama && <span>按全景照片</span>}</p>
    {rows.map(row => <div key={row.key} className="field-cameras-season-row">
      <p><strong>{row.label}</strong><span>{row.text ?? '—'}</span></p>
      {row.key === 'phenology' ? <PhenologyTrack points={points} axis={axis} /> : <AmountTrack points={shown} read={item => row.key === 'flower' ? item.flower : item.fruit} axis={axis} />}
      <ul className="ds-visually-hidden">{row.runs.map(text => <li key={text}>{text}</li>)}</ul>
    </div>)}
    <div className="field-cameras-season-axis" aria-hidden="true" ref={setPlot}>{monthTicks(axis).map(tick => <span key={tick.at} style={{ left: percent(axis, tick.at) }}>{tick.label}</span>)}</div>
    {/* 滑块单独一层：读屏不念滑块里面的内容，包住整张图的话上面的文字就读不到了 */}
    <div className="field-cameras-season-cursor" role="slider" tabIndex={0} aria-label="看哪一天" aria-valuemin={0} aria-valuemax={axis.days - 1} aria-valuenow={Math.max(0, (at ?? end) - start)} aria-valuetext={`${dayText(at ?? end)} ${valueText}`} onKeyDown={move} onBlur={() => setPicked(null)}>
      {at != null && at >= start && <i style={{ left: `${(at - start + .5) / axis.days * 100}%` }} />}
    </div>
  </div>
}

/** refresh：上面点“刷新”时变，跟着重读。 */
export function SeasonLine({ api, refresh = 0 }: { api: CameraApi; refresh?: number }) {
  const [season, setSeason] = useState<CameraSeason | null>(null), [error, setError] = useState(''), [denied, setDenied] = useState(false), [attempt, setAttempt] = useState(0)
  const [range, setRange] = useState('90'), [treeId, setTreeId] = useState('')
  useEffect(() => {
    const abort = new AbortController()
    setError('')
    // 一次读一年，换时间段不用再读
    api.season(365, abort.signal).then(value => {
      if (abort.signal.aborted) return
      if (!Array.isArray(value?.field) || !Array.isArray(value.trees)) setError('整季变化没有读全，请重试。')
      else { setSeason(value); setDenied(false) }
    }, reason => {
      if (abort.signal.aborted) return
      // “只看大屏”的人没有这项权限：整段不显示，也不报错
      if (reason && typeof reason === 'object' && 'status' in reason && reason.status === 403) setDenied(true)
      else setError(cameraError(reason))
    })
    return () => abort.abort()
  }, [api, refresh, attempt])
  const tree = season?.trees.some(item => item.tree_id === treeId) ? treeId : ''
  const points = useMemo(() => season ? toPoints(season, tree) : [], [season, tree])
  if (denied) return null
  // 整块地的当前由后端定；单棵树按同样的口径取最近 7 天里最后一天
  const currentAt = !season ? null : !tree ? season.current && dayIndex(season.current.day) : points.filter(point => point.at > dayIndex(season.to) - 7).at(-1)?.at
  return <section className="field-cameras-season" aria-label="整季变化">
    <header><h3>整季变化<Pill dot={false}>AI 分析</Pill></h3>
      {season && season.trees.length > 0 && <Select label="看哪棵树" fieldClassName="field-cameras-picker" value={tree} options={[{ value: '', label: '整块地' }, ...season.trees.map(item => ({ value: item.tree_id, label: `${item.code} ${item.name}` }))]} onChange={event => setTreeId(event.target.value)} />}
      {points.length > 0 && <Segmented label="时间范围" options={RANGES} value={range} onChange={setRange} />}
    </header>
    {error && <ErrorState compact title="整季变化没有读取成功" message={error} onRetry={() => setAttempt(value => value + 1)} />}
    {!season && !error && <Loading compact label="正在读取整季变化…" />}
    {season && (points.length ? <SeasonChart key={tree} season={season} points={points} range={Number(range)} current={points.find(point => point.at === currentAt)} /> : <p>还没有结论</p>)}
  </section>
}
