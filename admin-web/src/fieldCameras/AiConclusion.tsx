// 大图下面的“AI 分析”：来源写在标题右边；复核和初筛分开写，各标模型名。
import type { PhotoAi } from './api'
import { aiSource, passTitle, resultRows } from './aiText'

export function AiConclusion({ ai }: { ai: PhotoAi }) {
  // 接口按先后给，页面先写复核；没成的那一步没有内容，原因已经写在标题右边
  const passes = ai.passes.filter(pass => pass.status === 'SUCCEEDED' && pass.result).sort((a, b) => Number(a.role === 'SCREEN') - Number(b.role === 'SCREEN'))
  return <section className="field-cameras-ai" aria-label="AI 分析">
    <header><h4>AI 分析</h4><span>{aiSource(ai)}</span></header>
    {passes.length > 0 && <div className="field-cameras-ai-passes">{passes.map(pass => <div key={pass.role}>
      <h5>{passTitle(pass)}</h5>
      <dl>{resultRows(pass.result!).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
      {pass.result!.summary && <p>{pass.result!.summary}</p>}
    </div>)}</div>}
  </section>
}
