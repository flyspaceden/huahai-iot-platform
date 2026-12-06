// AI 识别结果：只渲染状态与结果（不含照片和按钮）。可能性只显示文字，不出现百分比；不显示用药。
import { Button, Pill } from '../design'
import { mediaUrl } from '../pathogenMedia'
import type { KbCandidate, KbImageKind, KbJob } from './kbRecognition.api'

const IMAGE_KIND_TEXT: Record<KbImageKind, string> = { PHONE_PHOTO: '手机照片', MICROSCOPE: '显微照片', UNKNOWN: '看不出照片类型' }
const LIKELIHOOD_TONE = { HIGH: 'warn', MEDIUM: 'info', LOW: 'neutral' } as const

function Candidate({ candidate, onOpenEntry }: { candidate: KbCandidate; onOpenEntry?: (c: KbCandidate) => void }) {
  const thumb = candidate.thumb ? mediaUrl(candidate.thumb) : undefined
  return <li className="kb-candidate">
    {thumb ? <img className="kb-candidate-thumb" src={thumb} alt="" /> : <span className="kb-candidate-thumb kb-candidate-thumb--empty">暂无图片</span>}
    <div className="kb-candidate-body">
      <div className="kb-candidate-head">
        {candidate.detail_available && onOpenEntry
          ? <Button size="sm" variant="text" aria-label={`查看条目：${candidate.name}`} onClick={() => onOpenEntry(candidate)}>{candidate.name}</Button>
          : <strong>{candidate.name}{!candidate.detail_available && '（已不在知识库）'}</strong>}
        <Pill tone={LIKELIHOOD_TONE[candidate.likelihood] ?? 'neutral'}>{candidate.likelihood_label}</Pill>
      </div>
      {candidate.latin && <em className="kb-candidate-latin">{candidate.latin}</em>}
      {candidate.reason && <p className="kb-candidate-reason">{candidate.reason}</p>}
    </div>
  </li>
}

export function KbResultView({ job, disclaimer, onOpenEntry, showModel = false }: { job: KbJob; disclaimer: string; onOpenEntry?: (c: KbCandidate) => void; showModel?: boolean }) {
  const model = showModel && job.model ? <p className="kb-result-model">模型：{job.model}</p> : null
  if (job.state === 'QUEUED' || job.state === 'RUNNING') {
    // 排队/识别中也可能带 message（系统正自动换后备模型），照常显示，继续等
    return <div className="kb-result">
      {/* message 放进 status 区，读屏会播报（如换后备模型的提示） */}
      <div role="status" aria-live="polite">
        <strong>{job.state_label}…</strong>
        {job.message && <p className="kb-result-hint">{job.message}</p>}
      </div>
      <p className="kb-result-hint">通常几秒到十几秒</p>
      {model}
    </div>
  }
  if (job.state !== 'SUCCEEDED' || !job.result) {
    return <div className="kb-result">
      <div><Pill tone="crit">{job.state_label}</Pill></div>
      {job.message && <p>{job.message}</p>}
      {model}
    </div>
  }
  const result = job.result
  return <div className="kb-result">
    <p className="kb-result-kind">照片类型：<span>{IMAGE_KIND_TEXT[result.image_kind] ?? IMAGE_KIND_TEXT.UNKNOWN}</span></p>
    {result.outcome === 'CANDIDATES' && <>
      {result.report_notice && <p className="kb-report-notice" role="note">{result.report_notice}</p>}
      <h4 className="kb-result-title">AI 认为可能是</h4>
      <ul className="kb-candidates">{result.candidates.map(c => <Candidate key={`${c.species_key}:${c.entry_id}`} candidate={c} onOpenEntry={onOpenEntry} />)}</ul>
    </>}
    {result.outcome !== 'CANDIDATES' && <>
      <h4 className="kb-result-title">{result.outcome === 'NO_MATCH' ? '库里没有匹配的' : '照片看不清或不像病害照片，建议重拍'}</h4>
      {result.no_match_reason && <p>{result.no_match_reason}</p>}
    </>}
    {model}
    <p className="kb-disclaimer">{disclaimer}</p>
  </div>
}
