// 短信登录 / 换绑手机号的错误提示：只说人话，不出现错误码，也不出现“验证器”。
// 只有“验证码真的不对”才说“验证码不正确”；其他二次验证 / 配置类原因给中性提示，不让人以为是自己填错了。
const WRONG_CODE = new Set(['INVALID_CODE', 'AUTH_MFA_CODE_INVALID', 'AUTH_MFA_CODE_REPLAYED'])
export const NEUTRAL_LOGIN_MESSAGE = '暂时无法完成登录，请稍后再试或改用账号密码登录'
export function phoneErrorMessage(error: unknown): string {
  const code = error && typeof error === 'object' && 'reasonCode' in error ? String(error.reasonCode) : error instanceof Error ? error.message : ''
  if (code.includes('SMS_UNAVAILABLE')) return '短信服务暂不可用，请稍后重试或联系管理员。'
  // 验证码不对：后端短信校验返回 INVALID_CODE，动态码不对 / 已用过返回 AUTH_MFA_CODE_INVALID / AUTH_MFA_CODE_REPLAYED
  if (WRONG_CODE.has(code)) return '验证码不正确，请重试'
  if (code === 'MFA_CODE_REQUIRED') return '请输入六位动态验证码后重试。'
  if (code.includes('ONBOARDING_REQUIRED')) return '账号尚未完成开通，请确认本人邀请；仍无法进入时请联系管理员。'
  if (code.includes('RATE_LIMITED')) return '请求过于频繁，请稍后重试。'
  if (code.includes('RECENT_AUTH') || code.includes('REAUTH') || code.includes('FRESH_AUTH')) return '请重新登录，并在 5 分钟内完成手机号更新。'
  // 其余二次验证 / 动态码相关原因（如 MFA_ENVELOPE_UNAVAILABLE、AUTH_MFA_NOT_ENROLLED、MFA_ENROLLMENT_*）不是填错，给中性提示
  if (code.includes('MFA') || code.includes('OTP')) return NEUTRAL_LOGIN_MESSAGE
  return '操作尚未完成，请检查填写内容和网络后重试；若持续失败，请联系管理员。'
}
