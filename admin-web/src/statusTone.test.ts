import { statusTone } from './statusTone'

// 与旧 App Status 组件（danger/warn/good/muted）逐条对照。
it.each([
  ['高', 'crit'], ['已拒绝', 'crit'], ['离线', 'crit'], ['已隔离', 'crit'], ['故障', 'crit'],
  ['中', 'warn'], ['测试生成数据', 'warn'], ['待审批', 'warn'], ['数据较早', 'warn'], ['需关注', 'warn'], ['维护中', 'warn'],
  ['正常', 'ok'], ['在线', 'ok'], ['已批准', 'ok'], ['已启用', 'ok'], ['已缓解', 'ok'], ['已通过', 'ok'],
  ['已锁定', 'neutral'], ['未启用', 'neutral'], ['未通过', 'neutral'], ['不在线', 'neutral'], ['已停用', 'neutral'], ['低', 'neutral'], ['', 'neutral'],
])('%s → %s', (label, tone) => { expect(statusTone(label)).toBe(tone) })
