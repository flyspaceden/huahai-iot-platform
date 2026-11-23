// 短信登录 / 换绑手机号的错误提示：验证码不对说人话；其他原因给中性提示；任何提示都不出现“验证器”。
import { NEUTRAL_LOGIN_MESSAGE, phoneErrorMessage } from './phoneErrors'

const failure = (reasonCode: string) => ({ reasonCode })

it('短信验证码 / 动态码真的不对：提示“验证码不正确，请重试”', () => {
  for (const code of ['INVALID_CODE', 'AUTH_MFA_CODE_INVALID', 'AUTH_MFA_CODE_REPLAYED']) {
    expect(phoneErrorMessage(failure(code))).toBe('验证码不正确，请重试')
  }
})

it('二次验证 / 配置类原因不是填错：给中性提示，不说“验证码不正确”', () => {
  for (const code of ['MFA_ENVELOPE_UNAVAILABLE', 'AUTH_MFA_NOT_ENROLLED', 'MFA_ENROLLMENT_NOT_ALLOWED', 'MFA_ENROLLMENT_EXISTS', 'AUTH_MFA_REQUIRED', 'AUTH_MFA_CHALLENGE_INVALID', 'OTP_INVALID']) {
    expect(phoneErrorMessage(failure(code))).toBe(NEUTRAL_LOGIN_MESSAGE)
  }
  expect(NEUTRAL_LOGIN_MESSAGE).toBe('暂时无法完成登录，请稍后再试或改用账号密码登录')
})

it('其余原因各有固定提示', () => {
  expect(phoneErrorMessage(failure('MFA_CODE_REQUIRED'))).toBe('请输入六位动态验证码后重试。')
  expect(phoneErrorMessage(new Error('MFA_CODE_REQUIRED'))).toBe('请输入六位动态验证码后重试。')
  expect(phoneErrorMessage(failure('SMS_UNAVAILABLE'))).toBe('短信服务暂不可用，请稍后重试或联系管理员。')
  expect(phoneErrorMessage(failure('RATE_LIMITED'))).toBe('请求过于频繁，请稍后重试。')
  expect(phoneErrorMessage(failure('SOMETHING_ELSE'))).toBe('操作尚未完成，请检查填写内容和网络后重试；若持续失败，请联系管理员。')
})

it('任何提示都不出现“验证器”', () => {
  for (const code of ['MFA_CODE_REQUIRED', 'AUTH_MFA_CODE_INVALID', 'INVALID_CODE', 'OTP_INVALID', 'MFA_ENROLLMENT_NOT_ALLOWED', 'MFA_ENVELOPE_UNAVAILABLE', 'AUTH_MFA_NOT_ENROLLED', 'ONBOARDING_EXPIRED', 'RATE_LIMITED', 'SOMETHING_ELSE']) {
    expect(phoneErrorMessage(failure(code))).not.toMatch(/验证器/)
  }
})
