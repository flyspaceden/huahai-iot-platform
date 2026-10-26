import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import MfaEnrollment from './MfaEnrollment'

const { adminApi } = vi.hoisted(() => ({
  adminApi: {
    mode: 'api' as const,
    startMfaEnrollment: vi.fn(),
    confirmMfaEnrollment: vi.fn(),
  },
}))
vi.mock('./api', () => ({ adminApi }))

describe('MFA 设置向导', () => {
  beforeEach(() => {
    adminApi.startMfaEnrollment.mockResolvedValue({ secret: 'SECRET-ONLY-IN-MEMORY', otpauthUri: 'otpauth://totp/test?secret=SECRET-ONLY-IN-MEMORY', algorithm: 'SHA1', digits: 6, periodSeconds: 30 })
    adminApi.confirmMfaEnrollment.mockResolvedValue({ recoveryCodes: ['code-1', 'code-2', 'code-3', 'code-4', 'code-5', 'code-6', 'code-7', 'code-8'] })
  })
  afterEach(() => vi.clearAllMocks())

  it('重新验证密码、确认六位码、一次性显示八个恢复码并等待保存确认', async () => {
    const completed = vi.fn()
    render(<MfaEnrollment onCompleted={completed} />)
    fireEvent.click(screen.getByRole('button', { name: '开始设置' }))
    fireEvent.change(screen.getByLabelText('当前密码'), { target: { value: 'password' } })
    fireEvent.click(screen.getByRole('button', { name: '重新验证并继续' }))
    expect(await screen.findByText('SECRET-ONLY-IN-MEMORY')).toBeInTheDocument()
    expect(screen.getByDisplayValue('otpauth://totp/test?secret=SECRET-ONLY-IN-MEMORY')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '我已添加，验证设备' }))
    fireEvent.change(screen.getByLabelText('身份验证器 6 位验证码'), { target: { value: '123456' } })
    fireEvent.click(screen.getByRole('button', { name: '确认双重验证' }))
    expect(await screen.findByText('code-8')).toBeInTheDocument()
    expect(screen.getAllByRole('listitem')).toHaveLength(8)
    const finish = screen.getByRole('button', { name: '已保存并重新登录' })
    expect(finish).toBeEnabled()
    fireEvent.click(finish)
    expect(completed).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(finish)
    await waitFor(() => expect(completed).toHaveBeenCalledTimes(1))
    expect(localStorage.length).toBe(0)
  })
})
