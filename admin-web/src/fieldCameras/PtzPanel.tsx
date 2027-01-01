// 调球机面板：打开先转到预置位拍预览，按方向键一步步挪，满意了存回这个预置位；关闭时告诉盒子调完了。
import { useEffect, useRef, useState } from 'react'
import { Button, Dialog, Segmented } from '../design'
import { cameraError, isRejected, minuteText, ptzFailText, useMedia, type CameraApi, type CameraBox, type CameraView, type PtzAction, type PtzBody, type PtzCommand, type PtzDirection, type PtzStep } from './api'

// 至少查 45 次；SENT 服务器会留到有效期后 10 秒，所以还在 SENT 就查到那时（再宽 5 秒），最多 60 次兜底时钟不准
const POLLS = 45, MAX_POLLS = 60, PREVIEW_POLLS = 15, SENT_GRACE_MS = 15_000
const TIMEOUT_TEXT = '没等到球机回话，请再试一次'
const STEPS = [{ value: 'SMALL', label: '小' }, { value: 'LARGE', label: '大' }]
const BLOCKED: Record<string, string> = { OFFLINE: '盒子离线', UNSUPPORTED: '盒子程序还不支持调整' }
/** 视角卡片上“调整”灰掉时写的原因；能调时为空。 */
export const ptzBlockedText = (view: CameraView) => view.ptz_adjust === 'OCCUPIED' ? `${view.ptz_occupied_by ?? '别人'}正在调整` : BLOCKED[view.ptz_adjust ?? ''] ?? ''

const reasonCode = (reason: unknown) => reason && typeof reason === 'object' && 'reasonCode' in reason ? String(reason.reasonCode) : ''
const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms))
const hourMinute = (value: string) => minuteText(value).slice(-5)

/** 下一个拍照钟点（北京时间）在 10 分钟内就返回“HH:00”。 */
export function captureSoon(hours: number[] | undefined, now = Date.now()) {
  if (!hours?.length) return ''
  const local = new Date(now + 8 * 3600_000), minutes = local.getUTCHours() * 60 + local.getUTCMinutes() + local.getUTCSeconds() / 60
  const next = [...hours].sort((a, b) => a - b).map(hour => hour * 60).find(at => at > minutes) ?? hours.reduce((a, b) => Math.min(a, b)) * 60 + 24 * 60
  return next - minutes <= 10 ? `${String((next / 60) % 24).padStart(2, '0')}:00` : ''
}

function Preview({ api, preview, alt }: { api: CameraApi; preview: { asset_id: string; captured_at: string } | null; alt: string }) {
  const media = useMedia(api, preview?.asset_id ?? '', true, !!preview)
  return <figure className="field-cameras-ptz-preview">
    <div className="field-cameras-full">{preview && media.status === 'ready' && <img src={media.url} alt={alt} />}</div>
    {preview && <figcaption>{hourMinute(preview.captured_at)} 拍</figcaption>}
  </figure>
}

export interface PtzPanelProps {
  api: CameraApi; view: CameraView
  /** 这台球机所在的盒子，用它的拍照钟点提醒。 */
  box: CameraBox | undefined
  onClose: () => void
  /** 存好预置位后刷新区块。 */
  onSaved: () => void
  /** 查结果的间隔，测试里调短。 */
  pollMs?: number
}
export function PtzPanel({ api, view, box, onClose, onSaved, pollMs = 2000 }: PtzPanelProps) {
  const presetNo = view.preset_no ?? 0
  const [busy, setBusy] = useState<PtzAction | null>(null), [message, setMessage] = useState(''), [preview, setPreview] = useState<PtzCommand['preview']>(null), [step, setStep] = useState<PtzStep>('LARGE'), [, setTick] = useState(0)
  const live = useRef(true), running = useRef<Promise<void> | null>(null), started = useRef(false), ended = useRef(false)
  // 结果不明（断网、5xx）的那条：再发同样的内容时沿用它的编号，服务器回原来那条
  const unsent = useRef<{ content: string; id: string } | null>(null)
  const blocked = ptzBlockedText(view)

  async function exchange(body: PtzBody) {
    const content = JSON.stringify(body)
    if (unsent.current?.content !== content) unsent.current = { content, id: crypto.randomUUID() }
    const id = unsent.current.id
    const show = (text: string) => { if (live.current) setMessage(text) }
    let row: PtzCommand
    try { row = await api.ptz(body, id) } catch (reason) {
      if (isRejected(reason)) unsent.current = null
      show(cameraError(reason)); return
    }
    unsent.current = null
    started.current = true
    const wantsPreview = body.action === 'GOTO' || body.action === 'STEP'
    for (let polls = 0, waited = 0; ;) {
      if (row.status === 'OK') {
        if (row.preview && live.current) setPreview(row.preview)
        if (!wantsPreview || row.preview) break
        if (waited++ >= PREVIEW_POLLS) { show(ptzFailText('SNAPSHOT_FAILED')); return }
      } else if (row.status === 'FAILED') { show(ptzFailText(row.error_code)); return }
      else if (row.status === 'EXPIRED' || (polls >= POLLS && !(row.status === 'SENT' && Date.now() < Date.parse(row.expires_at) + SENT_GRACE_MS)) || polls >= MAX_POLLS) { show(TIMEOUT_TEXT); return }
      // 关了面板也查到底：“结束”要等这条做完才能发
      await sleep(pollMs)
      polls++
      try { row = await api.ptzGet(id) } catch (reason) { if (isRejected(reason)) { show(cameraError(reason)); return } }
    }
    // 面板关了也刷新区块：卡片和照片历史要显示新版本
    if (body.action === 'SAVE') { show('已保存。'); onSaved() }
  }

  function send(action: PtzAction, direction: PtzDirection | null = null) {
    if (running.current || blocked) return
    setBusy(action); setMessage('')
    const body: PtzBody = { camera_id: view.camera_id, preset_no: presetNo, action, direction, step: direction ? step : null }
    running.current = exchange(body).finally(() => { running.current = null; if (live.current) setBusy(null) })
  }

  // 打开先转到这个预置位拍一张预览；不能调时什么都不发
  useEffect(() => {
    live.current = true
    send('GOTO')
    // 卸载（换地块、离开页面）也要发“结束”，不然别人看到的是“正在调整”；StrictMode 的假卸载马上又挂上，不发
    return () => { live.current = false; setTimeout(() => { if (!live.current) finish() }) }
    // 只在打开时发一次
  }, [])
  // 整点提醒每半分钟重算一次
  useEffect(() => { const timer = setInterval(() => setTick(value => value + 1), 30_000); return () => clearInterval(timer) }, [])

  /**
   * 发“结束”，只发一次：等手上这条做完（一台盒子同时只能有一条指令）；断网时用同一个编号再发一次；
   * 盒子还忙（上一条刚查到超时、服务器还没放）就等一会儿换个编号再发一次。不改界面状态。
   */
  function finish() {
    if (ended.current) return
    ended.current = true
    const pending = running.current
    const body: PtzBody = { camera_id: view.camera_id, preset_no: presetNo, action: 'END', direction: null, step: null }
    const attempt = async (id: string, busyRetry: boolean): Promise<void> => {
      for (let tries = 0; tries < 2; tries++) {
        try { await api.ptz(body, id); return } catch (reason) {
          if (!isRejected(reason)) continue
          if (busyRetry && reasonCode(reason) === 'CAMERA_PTZ_BUSY') { await sleep(pollMs * 5); return attempt(crypto.randomUUID(), false) }
          return
        }
      }
    }
    void (async () => { await pending; if (started.current) await attempt(crypto.randomUUID(), true) })()
  }
  function close() {
    live.current = false
    onClose()
    finish()
  }

  const soon = captureSoon(box?.schedule?.capture_hours)
  const off = !!busy || !!blocked
  const key = (label: string, direction: PtzDirection) => <Button disabled={off} onClick={() => send('STEP', direction)}>{label}</Button>
  return <Dialog open onClose={close} title={`调整：${view.name}（${view.camera_no}号球机）`} size="md"
    footer={<Button variant="primary" disabled={off} onClick={() => send('SAVE')}>存为预置位 {presetNo}</Button>}>
    <div className="field-cameras-ptz">
      <Preview api={api} preview={preview} alt={`${view.name} 预览`} />
      <div className="field-cameras-ptz-status" role="status">
        {blocked || (busy === 'SAVE' ? '保存中…' : busy ? '球机转动中，约 15 秒…' : message)}
        {soon && !blocked && <strong>{soon} 要整点拍照，没存的挪动会被冲掉</strong>}
      </div>
      <div className="field-cameras-ptz-controls">
        <div className="field-cameras-ptz-pad">
          <span />{key('上', 'UP')}<span />
          {key('左', 'LEFT')}<Button disabled={off} onClick={() => send('GOTO')}>回到预置位</Button>{key('右', 'RIGHT')}
          <span />{key('下', 'DOWN')}<span />
        </div>
        <div className="field-cameras-ptz-side">
          <Segmented label="步子" options={STEPS} value={step} onChange={value => setStep(value as PtzStep)} />
          {key('拉近', 'ZOOM_IN')}{key('拉远', 'ZOOM_OUT')}
        </div>
      </div>
    </div>
  </Dialog>
}
