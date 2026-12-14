// AI 会员拦下 AI 功能时给页面的一句话（原因码见 AI 计费第二期共用约定 A）；不是“失败”。
// 单独成小模块：质量报告等页面用它时不必带上 AI 会员页的接口代码。

/** 养殖质量报告“AI 解读”被 AI 会员拦下时的一句话；不是这三个码返回 null。 */
export function aiDenialText(code: string | null | undefined): string | null {
  if (code === 'AI_NOT_ENTITLED') return '还没开通 AI 会员，本版未生成综合解读；统计结果和正式报告仍可查看。'
  if (code === 'AI_EXPIRED') return 'AI 会员已到期，本版未生成综合解读；续费后新生成的报告会带解读。'
  if (code === 'AI_QUOTA_EXHAUSTED') return '本周 AI 额度已用完，本版未生成综合解读；周一 0 点重置。'
  return null
}
