// 基地页“摄像头”里一块地的内容：相机状态、今天各轮次、整季变化、照片墙；下方是登记和设置（有编辑权限）、存证（公司负责人）。
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { releaseFarmMediaUrl, type FarmClient } from '../api/farm'
import { QueuedPhoto } from '../api/queuedMedia'
import { Button, Dialog, EmptyState, ErrorState, ListFrame, Loading, Pill, Table, useServerList, type TableColumn } from '../design'
import { activeCameras, cameraApi, cameraError, cameraMediaQueue, isRejected, KIND_LABEL, minuteText, useCameraMediaLoad, type Camera, type CameraApi, type CameraBox, type CameraPhoto, type CameraSection, type CameraView, type PhotoAdjustment, type PtzPosition, type Round, type RoundState } from './api'
import { AiConclusion } from './AiConclusion'
import { CameraSettings, RemoveCamera } from './CameraForms'
import { DayJump, nextDay, useJumpable } from './DayJump'
import { PtzPanel, ptzBlockedText } from './PtzPanel'
import { SeasonLine } from './SeasonLine'
import { useViewList } from './viewList'
import './fieldCameras.css'

const ROUND_LABEL: Record<RoundState, string> = { COMPLETE: '收齐', PARTIAL: '部分', NOT_RECEIVED: '没收到', WAITING: '等待中' }
/** 没收到但缺的每张盒子都报了原因：盒子拍了、相机没拍成，叫“没拍到”。 */
const roundLabel = (round: Round) => round.state === 'NOT_RECEIVED' && round.missing.length > 0 && round.missing.every(item => item.reason) ? '没拍到' : ROUND_LABEL[round.state]
const REASON_LABEL: Record<string, string> = { UNREACHABLE: '连不上相机', AUTH_FAILED: '相机密码不对', TIMEOUT: '相机没响应', CARD_FULL: '存储卡满了' }
const cameraColumns: TableColumn<Camera>[] = [
  { key: 'slot_no', title: '编号', width: 60, render: camera => `${camera.slot_no}号` },
  { key: 'kind', title: '类型', minWidth: 140, truncate: true, render: camera => [KIND_LABEL[camera.kind], camera.model].filter(Boolean).join(' ') },
  { key: 'lan_address', title: '地址', width: 132 },
  { key: 'status', title: '状态', width: 88, render: camera => camera.offline ? <Pill tone="crit">掉线</Pill> : <Pill tone="ok">在用</Pill> },
  { key: 'last_photo_at', title: '最近照片', width: 112, render: camera => camera.last_photo_at ? minuteText(camera.last_photo_at) : '还没有' },
]

const missingText = (round: Round) => round.missing.map(item => `${item.camera_no ?? '?'}号相机${item.preset_no == null ? '' : ` 预置位${item.preset_no}`}：${(item.reason && REASON_LABEL[item.reason]) || (round.state === 'WAITING' ? '还没到' : '原因不明')}`)

/** 今天各轮次：悬停看缺哪几张；点一下把缺的列在下面（触屏、键盘也能看）。 */
function Rounds({ box }: { box: CameraBox }) {
  const [open, setOpen] = useState('')
  const shown = box.rounds_today.find(round => round.scheduled_at === open)
  if (!box.rounds_today.length) return null
  return <div className="field-cameras-rounds" role="group" aria-label={`${box.name}今天各轮次`}>
    {box.rounds_today.map(round => <button key={round.scheduled_at} type="button" className="field-cameras-round" data-state={round.state} title={missingText(round).join('\n') || undefined} aria-expanded={round.missing.length ? open === round.scheduled_at : undefined} disabled={!round.missing.length} onClick={() => setOpen(open === round.scheduled_at ? '' : round.scheduled_at)}>
      <strong>{minuteText(round.scheduled_at).slice(-5)}</strong>{' '}<span>{roundLabel(round)}{round.state === 'PARTIAL' && ` ${round.received}/${round.expected}`}</span>
    </button>)}
    {shown && <ul className="field-cameras-missing">{missingText(shown).map((text, index) => <li key={index}>{text}</li>)}</ul>}
  </div>
}

const CAPTURE_CHECK_MS = 15_000, CAPTURE_CHECKS = 24
/** 马上拍一次：三台相机各视角拍一轮。点过以后隔一会儿刷新一次，直到这一轮有结果（最多 6 分钟）。 */
function CaptureNow({ api, box, onRefresh, checkMs = CAPTURE_CHECK_MS }: { api: CameraApi; box: CameraBox; onRefresh: () => void; checkMs?: number }) {
  const [busy, setBusy] = useState(false), [message, setMessage] = useState(''), [asked, setAsked] = useState(''), [checks, setChecks] = useState(0)
  const command = useRef('')
  const round = asked ? box.rounds_today.find(item => Date.parse(item.scheduled_at) === Date.parse(asked)) : undefined
  const waiting = !!asked && (!round || round.state === 'WAITING') && checks < CAPTURE_CHECKS
  useEffect(() => {
    if (!waiting) return
    const timer = setTimeout(() => { setChecks(value => value + 1); onRefresh() }, checkMs)
    return () => clearTimeout(timer)
  }, [waiting, checks, checkMs, onRefresh])
  const blocked = !box.times?.supported ? '盒子程序升级后可用' : !box.times.online ? '盒子离线' : ''
  async function shoot() {
    setBusy(true); setMessage(''); setAsked('')
    command.current ||= crypto.randomUUID()  // 结果不明时再点，沿用同一个编号，不会多拍一轮
    try {
      const done = await api.write({ method: 'PUT', path: `/camera-boxes/${encodeURIComponent(box.gateway_id)}/schedule`, body: { capture_now: true } }, command.current) as { scheduled_at: string }
      command.current = ''; setChecks(0); setAsked(done.scheduled_at); onRefresh()
    } catch (reason) {
      if (isRejected(reason)) command.current = ''
      setMessage(cameraError(reason))
    } finally { setBusy(false) }
  }
  const text = blocked || message || (!asked ? '' : waiting ? (round?.received ? `正在拍，已收到 ${round.received}/${round.expected}` : '已通知盒子，约 1 分钟内开始拍') : round && round.state !== 'WAITING' ? `${minuteText(asked).slice(-5)} 这次${roundLabel(round)}` : round?.received ? `已收到 ${round.received}/${round.expected}` : '还没收到照片，请稍后刷新')
  return <div className="field-cameras-capture"><Button size="sm" loading={busy} disabled={!!blocked || waiting} onClick={() => { void shoot() }}>马上拍一次</Button><span role="status">{text}</span></div>
}

/** first：大图，马上取并排在最前；其余的快滚动到时才取。 */
function Photo({ api, assetId, alt, first = false }: { api: CameraApi; assetId: string; alt: string; first?: boolean }) {
  return <QueuedPhoto load={useCameraMediaLoad(api, assetId)} queue={cameraMediaQueue} release={releaseFarmMediaUrl} alt={alt} first={first} />
}

/** 这个视角版本归哪次调整管（存预置位加的版本，或之后改名、改用途加的版本）。 */
const adjustedAt = (adjustments: PhotoAdjustment[], viewId: string | undefined) => viewId === undefined ? undefined : adjustments.find(item => (item.view_ids ?? [item.view_id]).includes(viewId))
const degree = (value: number | null) => value == null ? '—' : `${value}°`
const positionText = (position: PtzPosition | null) => position ? `水平 ${degree(position.pan_deg)} 俯仰 ${degree(position.tilt_deg)} 变倍 ${position.zoom ?? '—'}` : '—'

/** 照片历史里的“方向调整”分隔线：点开看谁调的、调整前后的位置。 */
function AdjustMark({ adjustment }: { adjustment: PhotoAdjustment }) {
  const [open, setOpen] = useState(false)
  return <div className="field-cameras-adjust">
    <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}>方向调整 {minuteText(adjustment.adjusted_at)}</button>
    {open && <dl>
      <dt>调整人</dt><dd>{adjustment.adjusted_by}</dd>
      <dt>调整前</dt><dd>{positionText(adjustment.before)}</dd>
      <dt>调整后</dt><dd>{positionText(adjustment.position)}</dd>
    </dl>}
  </div>
}

/** 比那天最后一刻早的照片：照片编号给最小的，下一天零点整的那张不算。 */
const upTo = (day: string) => `${nextDay(day)}T00:00:00+08:00|00000000-0000-0000-0000-000000000000`

/** 一个视角的大图和历史照片。 */
function ViewHistory({ api, view }: { api: CameraApi; view: CameraView }) {
  const [day, setDay] = useState('')
  const [current, setCurrent] = useState<Pick<CameraPhoto, 'asset_id' | 'captured_at' | 'ai'> | null>(view.latest)
  /** 每个翻页位置前面那张照片是哪个视角版本：分隔线要看相邻两张，跨页也一样。 */
  const above = useRef(new Map<string, string>())
  const list = useServerList({
    id: 'cameras.photos', scope: `${view.view_id}|${day}`, cursorOnly: true, message: cameraError,
    load: async ({ cursor, limit, signal }) => {
      const page = await api.photos(view, cursor ?? (day ? upTo(day) : null), limit, signal), last = page.items.at(-1)
      if (page.next_before && last) above.current.set(page.next_before, last.view_id)
      // 最新一页的上面是现在的方向（调整后还没拍到照片时分隔线放最前）；跳到某天时不知道上面是哪张
      return { items: page.items, next_cursor: page.next_before, adjustments: page.adjustments ?? [], above: cursor ? above.current.get(cursor) : day ? undefined : view.view_id }
    },
  })
  const frame = useJumpable(list, day)
  const photos = list.rows, adjustments = list.data?.adjustments ?? []
  // 刚打开时的大图来自视角的 latest，不带结论：到照片列表里找同一张，找到就记着，翻页后还在
  const same = photos.find(photo => photo.asset_id === current?.asset_id)
  useEffect(() => { if (same) setCurrent(same) }, [same])
  const ai = (same ?? current)?.ai
  // 跳到某天：大图换成那天最后一张
  const jumped = useRef('')
  useEffect(() => {
    if (jumped.current === day || !list.data) return
    jumped.current = day
    setCurrent(photos[0] ?? view.latest)
  }, [day, list.data]) // eslint-disable-line react-hooks/exhaustive-deps
  /** 新的在前：上面一张归一次调整、这张不归同一次时，分隔线插在两张之间。 */
  const markAt = (index: number) => {
    const mark = adjustedAt(adjustments, index ? photos[index - 1].view_id : list.data?.above)
    return mark && mark !== adjustedAt(adjustments, photos[index].view_id) ? <AdjustMark adjustment={mark} /> : null
  }
  return <div className="field-cameras-history">
    {current && <figure><div className="field-cameras-full"><Photo first key={current.asset_id} api={api} assetId={current.asset_id} alt={`${view.name} ${minuteText(current.captured_at)}`} /></div><figcaption>{minuteText(current.captured_at)}</figcaption></figure>}
    {ai && <AiConclusion ai={ai} />}
    <ListFrame list={frame} label="照片" unit="张" tools={<DayJump day={day} onDay={setDay} />} empty={day ? '这天和更早都没有照片' : '还没有照片'}>
      <div className="field-cameras-strip">
        {photos.map((photo, index) => <Fragment key={photo.photo_id}>
          {markAt(index)}
          <button type="button" className="field-cameras-tile" aria-pressed={photo.asset_id === current?.asset_id} onClick={() => setCurrent(photo)}>
            <span className="field-cameras-thumb"><Photo api={api} assetId={photo.thumb_asset_id ?? photo.asset_id} alt="" /></span>
            <span className="field-cameras-time">{minuteText(photo.captured_at)}{photo.kind === 'INTRUSION' && ' 夜间'}</span>
          </button>
        </Fragment>)}
      </div>
    </ListFrame>
  </div>
}

/** canAdjust：能调球机（有编辑权限）；球机视角卡片下才有“调整”。 */
function PhotoWall({ api, section, views, canAdjust, onSaved }: { api: CameraApi; section: CameraSection; views: CameraView[]; canAdjust: boolean; onSaved: () => void }) {
  const [open, setOpen] = useState<CameraView | null>(null), [adjusting, setAdjusting] = useState<CameraView | null>(null)
  const list = useViewList('cameras.views', section.unit.unit_id, views)
  if (!views.length) return null
  return <>
    <ListFrame list={list} label="视角" unit="个" search="视角名称" sortable><div className="field-cameras-wall">
      {list.rows.map(view => <div key={view.view_id} className="field-cameras-card">
        <button type="button" className="field-cameras-tile" disabled={!view.latest} onClick={() => setOpen(view)}>
          <span className="field-cameras-thumb">{view.latest ? <Photo api={api} assetId={view.latest.thumb_asset_id ?? view.latest.asset_id} alt={view.name} /> : <span>还没有照片</span>}</span>
          <strong>{view.name}{!view.active && '（已停用）'}</strong>
          {view.latest && <span className="field-cameras-time">{minuteText(view.latest.captured_at)}</span>}
        </button>
        {canAdjust && view.ptz_adjust && <div className="field-cameras-adjust-entry">
          <Button size="sm" disabled={view.ptz_adjust !== 'READY'} onClick={() => setAdjusting(view)}>调整</Button>
          {ptzBlockedText(view) && <span>{ptzBlockedText(view)}</span>}
        </div>}
      </div>)}
    </div></ListFrame>
    <Dialog open={!!open} onClose={() => setOpen(null)} title={open?.name ?? ''} size="md">{open && <ViewHistory api={api} view={open} />}</Dialog>
    {adjusting && <PtzPanel key={adjusting.view_id} api={api} view={adjusting} box={section.boxes.find(box => box.cameras.some(camera => camera.camera_id === adjusting.camera_id))} onClose={() => setAdjusting(null)} onSaved={onSaved} />}
  </>
}

export interface FieldCamerasProps {
  client: FarmClient; company: string; unitId: string; canEdit: boolean
  /** 标题旁边的控件（选地块）。 */
  picker?: ReactNode
}
export function FieldCameras({ client, company, unitId, canEdit, picker }: FieldCamerasProps) {
  const api = useMemo(() => cameraApi(client, company, unitId), [client, company, unitId])
  const [loaded, setLoaded] = useState<{ api: CameraApi; section: CameraSection } | null>(null), [failed, setFailed] = useState<{ api: CameraApi; message: string } | null>(null), [loading, setLoading] = useState(true), [removing, setRemoving] = useState<Camera | null>(null), [round, setRound] = useState(0)
  const refresh = useCallback(() => setRound(value => value + 1), [])
  useEffect(() => {
    const abort = new AbortController()
    setLoading(true); setFailed(null)
    api.section(abort.signal).then(value => {
      if (abort.signal.aborted) return
      if (!Array.isArray(value?.boxes) || !Array.isArray(value.views) || !Array.isArray(value.sample_trees)) setFailed({ api, message: '摄像头资料没有读全，请重试。' })
      else setLoaded({ api, section: value })
      setLoading(false)
    }, reason => { if (!abort.signal.aborted) { setFailed({ api, message: cameraError(reason) }); setLoading(false) } })
    return () => abort.abort()
  }, [api, round])
  // 换了地块或公司，上一块的资料和报错都不再显示。
  const section = loaded?.api === api ? loaded.section : null, error = failed?.api === api ? failed.message : ''
  const boxes = section?.boxes.filter(box => activeCameras(box).length) ?? []
  const editable = canEdit && !!section?.can_edit
  const columns = editable ? [...cameraColumns, { key: 'remove', title: '操作', width: 84, render: (camera: Camera) => <Button size="sm" variant="danger" aria-label={`删除${camera.slot_no}号相机`} onClick={() => setRemoving(camera)}>删除</Button> }] : cameraColumns
  const views = section?.views.filter(view => view.active || view.latest) ?? []
  return <section className="places-section field-cameras-section" aria-label="摄像头">
    <header><h2>摄像头</h2>{picker}<Button loading={loading} onClick={refresh}>刷新</Button></header>
    {/* 按地块重新挂载：打开的弹窗、填了一半的计划不带到另一块地 */}
    <div className="field-cameras" key={unitId}>
      {error && <ErrorState compact title="摄像头资料没有读取成功" message={error} onRetry={refresh} />}
      {!section && !error && <Loading compact label="正在读取摄像头…" />}
      {section && <>
        {!boxes.length && !views.length && <EmptyState compact title="还没有登记相机" />}
        {boxes.map(box => <div className={editable ? 'field-cameras-box field-cameras-box--edit' : 'field-cameras-box'} key={box.gateway_id}>
          <h3>{box.name}{box.auth_status !== 'ACTIVE' && <Pill tone="warn">盒子未启用</Pill>}</h3>
          <Table label={`${box.name}的相机`} columns={columns} rows={activeCameras(box)} rowKey="camera_id" />
          {canEdit && section.can_edit && <CaptureNow api={api} box={box} onRefresh={refresh} />}
          <Rounds box={box} />
        </div>)}
        {(boxes.length > 0 || views.length > 0) && <SeasonLine api={api} refresh={round} />}
        <PhotoWall api={api} section={section} views={views} canAdjust={canEdit && section.can_edit} onSaved={refresh} />
        {(canEdit && section.can_edit || section.can_view_evidence) && <CameraSettings api={api} section={section} canEdit={canEdit && section.can_edit} onSaved={refresh} />}
        {removing && <RemoveCamera api={api} camera={removing} onClose={() => setRemoving(null)} onSaved={refresh} />}
      </>}
    </div>
  </section>
}
