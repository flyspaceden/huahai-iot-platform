// 短信登录 / 换绑手机号的错误提示：验证码不对说人话；任何提示都不出现“验证器”。
import { phoneErrorMessage } from './phoneErrors'

const failure = (reasonCode: string) => ({ reasonCode })

it('短信验证码不对：提示“验证码不正确，请重试”', () => {
  // 后端短信登录 / 换绑返回 INVALID_CODE；动态码不对返回 AUTH_MFA_CODE_INVALID
  for (const code of ['INVALID_CODE', 'AUTH_MFA_CODE_INVALID', 'CODE_INVALID']) {
    expect(phoneErrorMessage(failure(code))).toBe('验证码不正确，请重试')
  }
})

it('任何提示都不出现“验证器”', () => {
  for (const code of ['MFA_CODE_REQUIRED', 'AUTH_MFA_CODE_INVALID', 'INVALID_CODE', 'OTP_INVALID', 'MFA_ENROLLMENT_NOT_ALLOWED', 'ONBOARDING_EXPIRED', 'RATE_LIMITED', 'SOMETHING_ELSE']) {
    expect(phoneErrorMessage(failure(code))).not.toMatch(/验证器/)
  }
  expect(phoneErrorMessage(new Error('MFA_CODE_REQUIRED'))).not.toMatch(/验证器/)
})
