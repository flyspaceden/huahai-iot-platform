// 判断 AI 结果：说对了 / 说错了，说错时选出正确答案（当前公司品种清单里的条目、库里没有+名称、照片看不清）。
// 品种清单只有一项时（锦鲤公司只有锦鲤）不显示品种下拉，条目直接取那一项。
// 说对了一律显式带上用户看到/选中的候选（这些判断以后是训练数据），不依赖服务端默认取 AI 第一个。
import { useEffect, useId, useState } from 'react'
import { Button, Select, TextField } from '../design'
import type { KbJob, KbReviewBody, KbSpecies } from './kbRecognition.api'

type CatalogModule = typeof import('./kbKnowledgeCatalog')
type WrongType = 'ENTRY' | 'NOT_IN_LIBRARY' | 'UNCLEAR'
export type KbReviewInput = Omit<KbReviewBody, 'client_command_id'>

const WRONG_OPTIONS: Array<{ value: WrongType; label: string }> = [
  { value: 'ENTRY', label: '是知识库里的另一个条目' },
  { value: 'NOT_IN_LIBRARY', label: '库里没有' },
  { value: 'UNCLEAR', label: '照片看不清，判不了' },
]

export function KbReviewForm({ job, species, onSubmit, busy }: { job: KbJob; species: KbSpecies[]; onSubmit: (body: KbReviewInput) => void; busy: boolean }) {
  const groupId = useId()
  const outcome = job.result?.outcome
  const candidates = outcome === 'CANDIDATES' ? job.result?.candidates ?? [] : []
  // 有候选结果却没有能展示的候选时，不提供“说对了”
  const canCorrect = outcome === 'NO_MATCH' || outcome === 'UNCLEAR' || candidates.length > 0
  const [verdict, setVerdict] = useState<'CORRECT' | 'WRONG' | null>(null)
  // 只有一个候选时就是它；多个候选必须由用户选
  const [picked, setPicked] = useState<number | null>(candidates.length === 1 ? 0 : null)
  const [wrongType, setWrongType] = useState<WrongType | null>(null)
  // 记录的品种不在当前公司可选清单里（如公司已不是锦鲤公司）时退回清单第一项
  const defaultSpecies = species.some(s => s.key === job.species_key) ? job.species_key : species[0]?.key ?? job.species_key
  const [speciesKey, setSpeciesKey] = useState(defaultSpecies)
  const [entryId, setEntryId] = useState('')
  const [name, setName] = useState('')
  const [catalog, setCatalog] = useState<CatalogModule | 'error' | null>(null)

  const needCatalog = verdict === 'WRONG' && wrongType === 'ENTRY'
  useEffect(() => {
    if (!needCatalog || (catalog && catalog !== 'error')) return
    let live = true
    import('./kbKnowledgeCatalog').then(mod => { if (live) setCatalog(mod) }, () => { if (live) setCatalog('error') })
    return () => { live = false }
  }, [needCatalog, catalog])

  const trimmed = name.trim()
  const nameLength = Array.from(trimmed).length
  const nameTooLong = nameLength > 60
  const entryOptions = catalog && catalog !== 'error' ? catalog.kbEntryOptions(speciesKey) : []

  let body: KbReviewInput | null = null
  if (verdict === 'CORRECT') {
    if (outcome !== 'CANDIDATES') body = { verdict: 'CORRECT' }
    else if (picked !== null && candidates[picked]) {
      const c = candidates[picked]
      body = { verdict: 'CORRECT', answer: { type: 'ENTRY', species_key: c.species_key, entry_id: c.entry_id } }
    }
  } else if (verdict === 'WRONG') {
    if (wrongType === 'ENTRY' && entryId) body = { verdict: 'WRONG', answer: { type: 'ENTRY', species_key: speciesKey, entry_id: entryId } }
    else if (wrongType === 'NOT_IN_LIBRARY' && nameLength >= 1 && !nameTooLong) body = { verdict: 'WRONG', answer: { type: 'NOT_IN_LIBRARY', name: trimmed } }
    else if (wrongType === 'UNCLEAR') body = { verdict: 'WRONG', answer: { type: 'UNCLEAR' } }
  }

  const reset = () => {
    setVerdict(null); setPicked(candidates.length === 1 ? 0 : null); setWrongType(null)
    setSpeciesKey(defaultSpecies); setEntryId(''); setName('')
  }

  return <fieldset className="kb-review-form" disabled={busy}>
    <legend>判断 AI 结果</legend>
    <div className="kb-review-verdicts">
      {canCorrect && <Button aria-pressed={verdict === 'CORRECT'} variant={verdict === 'CORRECT' ? 'primary' : 'secondary'} onClick={() => setVerdict('CORRECT')}>说对了</Button>}
      <Button aria-pressed={verdict === 'WRONG'} variant={verdict === 'WRONG' ? 'primary' : 'secondary'} onClick={() => setVerdict('WRONG')}>说错了</Button>
    </div>

    {verdict === 'CORRECT' && candidates.length > 1 && <fieldset className="kb-review-choices">
      <legend>正确的是哪一个</legend>
      {candidates.map((c, index) => <label key={`${c.species_key}:${c.entry_id}`} className="kb-review-choice">
        <input type="radio" name={`${groupId}-pick`} checked={picked === index} onChange={() => setPicked(index)} />
        <span>{c.name}</span>
      </label>)}
    </fieldset>}

    {verdict === 'WRONG' && <div className="kb-review-wrong">
      <fieldset className="kb-review-choices">
        <legend>正确答案</legend>
        {WRONG_OPTIONS.map(option => <label key={option.value} className="kb-review-choice">
          <input type="radio" name={`${groupId}-wrong`} checked={wrongType === option.value} onChange={() => setWrongType(option.value)} />
          <span>{option.label}</span>
        </label>)}
      </fieldset>
      {wrongType === 'ENTRY' && <>
        {species.length > 1 && <Select label="品种" value={speciesKey} options={species.map(s => ({ value: s.key, label: s.name }))} onChange={event => { setSpeciesKey(event.target.value); setEntryId('') }} />}
        {catalog === 'error'
          ? <p role="alert">条目清单暂不可用，可改选「库里没有」或「照片看不清，判不了」</p>
          : catalog
            ? <Select label="条目" value={entryId} placeholder="请选择条目" options={entryOptions.map(e => ({ value: e.entry_id, label: e.latin ? `${e.name}（${e.latin}）` : e.name }))} onChange={event => setEntryId(event.target.value)} />
            : <p>正在读取条目…</p>}
      </>}
      {wrongType === 'NOT_IN_LIBRARY' && <TextField label="名称" value={name} placeholder="填写名称（1～60 字）" error={nameTooLong ? '名称需 1～60 字' : undefined} onChange={event => setName(event.target.value)} />}
    </div>}

    {verdict && <div className="kb-review-actions">
      <Button variant="primary" disabled={!body} loading={busy} onClick={() => { if (body) onSubmit(body) }}>提交判断</Button>
      <Button onClick={reset}>取消</Button>
    </div>}
  </fieldset>
}
