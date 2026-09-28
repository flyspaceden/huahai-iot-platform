import { useEffect, useRef, useState } from 'react'
import './command-disease-preview.css'

type Rule = { id: string; status: string; detail: string }
type Preview = { source_type: string; data_truth: string; sector: string; step: number; scenario: { label: string }; rules: Rule[]; events: { id: string; status: string; severity?: string; ack?: unknown }[] }
const enabled = import.meta.env.VITE_DISEASE_DEMO_PREVIEW === '1'

export default function CommandDiseasePreview({ previewEnabled = enabled }: { previewEnabled?: boolean } = {}) {
  const localPreview = previewEnabled && ['127.0.0.1', 'localhost'].includes(location.hostname)
  const [current, setCurrent] = useState<Preview | null>(null)
  const [error, setError] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const opener = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (!localPreview) return
    let active = true
    const read = async () => {
      if (document.hidden) return
      try {
        const response = await fetch('/disease-preview/api/state', { cache: 'no-store' })
        if (!response.ok) throw new Error('本地演示服务暂不可用')
        const value = await response.json() as Preview
        if (value.source_type !== 'TEST_GENERATOR' || value.data_truth !== 'TEST_ONLY' || !Array.isArray(value.rules) || !Array.isArray(value.events)) throw new Error('演示来源或数据格式无效')
        if (active) { setCurrent(value); setError('') }
      } catch (reason) { if (active) { setCurrent(null); setError(reason instanceof Error ? reason.message : '读取失败') } }
    }
    void read()
    const timer = setInterval(() => { void read() }, 5000)
    return () => { active = false; clearInterval(timer) }
  }, [])
  if (!localPreview) return null
  const breaches = current?.rules.filter(rule => rule.status === 'breach') ?? []
  const active = current?.events.filter(event => event.status === 'OPEN').length ?? 0
  const urgent = current?.events.some(event => event.status === 'OPEN' && event.severity === '严重预警' && !event.ack)
  return <section className="command-disease-preview" data-risk={urgent ? 'critical' : breaches.length ? 'warning' : 'none'}>
    <header><strong>水产与种植病害预警</strong><span>独立演示</span></header>
    {current ? <><p>{current.scenario.label} · {current.sector === 'plant' ? '种植' : '水产'}第{current.step}小时 · {active}项演示待处理</p>{breaches.length ? <ol>{breaches.slice(0, 2).map(rule => <li key={rule.id}>{rule.detail}</li>)}</ol> : <p>展示的标准条款暂无越界；病害环境线索见详情。</p>}</> : <p>{error || '正在读取本地演示状态…'}</p>}
    <small>独立演示，不属于当前基地；不计入顶部待处置数。</small>
    <button ref={opener} type="button" onClick={() => dialog.current?.showModal()}>查看预警详情</button>
    <dialog ref={dialog} className="command-disease-dialog" onClose={() => opener.current?.focus()} aria-label="水产与种植病害预警演示"><header><strong>病害预警演示</strong><span>测试数据</span><button type="button" onClick={() => dialog.current?.close()}>返回大屏</button></header><iframe title="病害预警与处置演示" src="http://127.0.0.1:8769/" loading="lazy" /></dialog>
  </section>
}
