// 提醒线编辑（塘提醒项与公司默认值共用）：每个指标一组 —— 开关、预警上下限、严重上下限、持续分钟。
// 一组一个 fieldset（读屏名称 = 指标名），窄屏时字段自动换行；校验与后端 AlertLevels 一致。
import { useState } from 'react'
import { Button, IconButton, NumberField, Pill, Select, Switch } from '../design'
import { LEVEL_KEYS, metricName, toDraft, validateLevels, valueText, type AlertItem, type LevelDraft, type MetricOption } from './api'
import { shortTime } from '../pondBoard/time'

export interface LevelRow { draft: LevelDraft; item: Pick<AlertItem, 'metric_code' | 'name' | 'unit'> & Partial<AlertItem> }

const levelLabels: Record<(typeof LEVEL_KEYS)[number], string> = { warn_low: '预警下限', warn_high: '预警上限', crit_low: '严重下限', crit_high: '严重上限' }
const probeTone = { OK: 'ok', UNBOUND: 'warn', NO_DATA: 'neutral' } as const
const probeText = { OK: '探头正常', UNBOUND: '探头未绑定', NO_DATA: '暂无可用数据' } as const

export function rowsFrom(items: AlertItem[]): LevelRow[] {
  return items.map(item => ({ item, draft: toDraft(item) }))
}

/** 页面上的提醒项和已保存的不一样（改过、添加或移除过）。 */
export function rowsChanged(rows: LevelRow[], items: AlertItem[]): boolean {
  return JSON.stringify(rows.map(row => row.draft)) !== JSON.stringify(items.map(toDraft))
}

/**
 * 塘提醒项保存时要提交的行：已设置过的（configured 不是 false）、新添加的、以及用户开启或改过的预填项。
 * 后端整塘保存“提交了什么就是什么”，没提交的指标仍按公司默认值以“未开启”预填显示。
 */
export function rowsToSubmit(rows: LevelRow[]): LevelRow[] {
  return rows.filter(row => {
    if (row.item.configured !== false) return true
    const original = toDraft(row.item as AlertItem)
    return (Object.keys(original) as Array<keyof LevelDraft>).some(key => original[key] !== row.draft[key])
  })
}

/** 全部校验：返回 { 指标代码: 错误 }；空对象表示通过。 */
export function validateRows(rows: LevelRow[]): Record<number, string> {
  const errors: Record<number, string> = {}
  for (const row of rows) {
    const error = validateLevels(row.draft)
    if (error) errors[row.draft.metric_code] = error
  }
  return errors
}

interface Props {
  rows: LevelRow[]
  onChange: (rows: LevelRow[]) => void
  errors: Record<number, string>
  metricOptions: MetricOption[]
  /** 塘提醒项：有开关、可移除；公司默认值：没有开关、不能移除。 */
  mode: 'unit' | 'defaults'
  readOnly?: boolean
}

export default function LevelEditor({ rows, onChange, errors, metricOptions, mode, readOnly = false }: Props) {
  const [adding, setAdding] = useState('')
  const used = new Set(rows.map(row => row.draft.metric_code))
  const addable = metricOptions.filter(option => !used.has(option.code))
  const update = (code: number, patch: Partial<LevelDraft>) =>
    onChange(rows.map(row => (row.draft.metric_code === code ? { ...row, draft: { ...row.draft, ...patch } } : row)))

  function add() {
    const option = metricOptions.find(o => String(o.code) === adding)
    if (!option) return
    onChange([...rows, {
      item: { metric_code: option.code, name: metricName(option.name), unit: option.unit },
      draft: { metric_code: option.code, enabled: true, warn_low: '', warn_high: '', crit_low: '', crit_high: '', sustain_minutes: '15' },
    }])
    setAdding('')
  }

  return (
    <div className="alert-levels">
      {rows.length === 0 && <p className="alert-muted">还没有提醒项，请在下方添加指标。</p>}
      {rows.map(({ item, draft }) => {
        const unit = item.unit ?? undefined
        const error = errors[draft.metric_code]
        // 地块没自设、正在按国家标准判断的项：没改动时不提交（rowsToSubmit 按 configured=false 过滤），改了才成为自设线
        const standard = item.source === 'STANDARD'
        return (
          <fieldset key={draft.metric_code} className="alert-level" data-off={mode === 'unit' && !draft.enabled ? 'true' : undefined}>
            <legend className="alert-level__legend">{metricName(item.name)}</legend>
            <div className="alert-level__head">
              <span className="alert-level__meta">
                {standard && <Pill tone="info">按国家标准</Pill>}
                {unit && <span>单位 {unit}</span>}
                {item.probe_state && <Pill tone={probeTone[item.probe_state]}>{probeText[item.probe_state]}</Pill>}
                {item.last_value != null && (
                  <span className="alert-level__reading">最近 {valueText(item.last_value)}{unit ? ` ${unit}` : ''}{item.last_observed_at ? ` · ${shortTime(item.last_observed_at)}` : ''}</span>
                )}
              </span>
              {mode === 'unit' && (
                <span className="alert-level__toggles">
                  <Switch label="开启" checked={draft.enabled} disabled={readOnly} onChange={checked => update(draft.metric_code, { enabled: checked })} />
                  {!readOnly && !standard && <IconButton label={`移除${metricName(item.name)}`} icon="×" size="sm" onClick={() => onChange(rows.filter(row => row.draft.metric_code !== draft.metric_code))} />}
                </span>
              )}
            </div>
            {standard && item.standard_text && (
              <p className="alert-muted">{item.standard_text}。改了下面的线就按你设的线判断；关掉开关就是这一项不报。</p>
            )}
            <div className="alert-level__fields">
              {LEVEL_KEYS.map(key => (
                <NumberField key={key} label={levelLabels[key]} unit={unit} value={draft[key]} disabled={readOnly}
                  placeholder="不设" onChange={event => update(draft.metric_code, { [key]: event.target.value })} />
              ))}
              <NumberField label="持续（分钟）" inputMode="numeric" value={draft.sustain_minutes} disabled={readOnly}
                onChange={event => update(draft.metric_code, { sustain_minutes: event.target.value })} />
            </div>
            {error && <p className="alert-error" role="alert">{metricName(item.name)}：{error}</p>}
          </fieldset>
        )
      })}
      {!readOnly && addable.length > 0 && (
        <div className="alert-level-add">
          <Select label="添加指标" value={adding} placeholder="选择指标" onChange={event => setAdding(event.target.value)}
            options={addable.map(option => ({ value: String(option.code), label: option.unit ? `${metricName(option.name)}（${option.unit}）` : metricName(option.name) }))} />
          <Button disabled={!adding} onClick={add}>添加指标</Button>
        </div>
      )}
    </div>
  )
}
