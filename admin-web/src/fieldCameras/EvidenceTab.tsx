// 摄像头设置里的“存证”：每天一个摘要，点“核对”重新算一遍，看照片和结论有没有被改过、换过。
import { useState } from 'react'
import { Button, ListFrame, Table, useServerList, type TableColumn } from '../design'
import Identifier from '../Identifier'
import { cameraError, type CameraApi, type EvidenceDay } from './api'
import { checkLines } from './aiText'
import { DayJump, nextDay, useJumpable } from './DayJump'

type Outcome = { busy?: boolean; lines?: string[]; error?: string }

export function EvidenceTab({ api }: { api: CameraApi }) {
  const [day, setDay] = useState('')
  const list = useServerList({
    id: 'cameras.evidence', scope: `${api.company}|${day}`, cursorOnly: true, message: cameraError,
    load: async ({ cursor, limit, signal }) => { const page = await api.evidence(cursor ?? (day ? nextDay(day) : null), limit, signal); return { items: page.items, next_cursor: page.next_before } },
  })
  const frame = useJumpable(list, day)
  // 按日期记着，翻走再翻回来还在
  const [outcomes, setOutcomes] = useState<Record<string, Outcome>>({})
  async function check(day: string) {
    const put = (outcome: Outcome) => setOutcomes(previous => ({ ...previous, [day]: outcome }))
    put({ busy: true })
    try {
      const lines = checkLines(await api.evidenceCheck(day))
      put(lines.length ? { lines } : { error: '核对结果没有读全，请重试。' })
    } catch (reason) { put({ error: cameraError(reason) }) }
  }
  const columns: TableColumn<EvidenceDay>[] = [
    { key: 'day', title: '日期', width: 116 },
    { key: 'photo_count', title: '照片', width: 64, align: 'right' },
    { key: 'judgment_count', title: '结论', width: 64, align: 'right' },
    { key: 'digest', title: '摘要', width: 212, render: row => <Identifier value={row.digest} label="摘要" /> },
    { key: 'check', title: '核对', minWidth: 230, render: row => {
      const outcome = outcomes[row.day] ?? {}
      return <div className="field-cameras-check">
        <Button size="sm" loading={outcome.busy} onClick={() => void check(row.day)}>核对</Button>
        <div role="status">{outcome.lines?.map(line => <span key={line} data-bad={line.startsWith('对不上') || undefined} data-good={line === '对得上' || undefined}>{line}</span>)}{outcome.error && <span>{outcome.error}</span>}</div>
      </div>
    } },
  ]
  return <ListFrame list={frame} label="存证" unit="天" tools={<DayJump day={day} onDay={setDay} />} empty={day ? '这天和更早都没有摘要' : '还没有摘要'}>
    <Table className="field-cameras-evidence" label="存证" columns={columns} rows={list.rows} rowKey="day" rowTone={row => outcomes[row.day]?.lines?.some(line => line.startsWith('对不上')) ? 'crit' : undefined} />
  </ListFrame>
}
