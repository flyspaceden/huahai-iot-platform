// 后台顶栏（完整外壳、精简外壳、独立接入页共用）：左侧选公司（只有一家公司时只显示公司名；平台管理员在平台页面固定“全部公司”），
// 右侧在所有页面一致：用户名、更换手机号、修改密码（短信开通的账号为“设置登录密码”）、退出（手机号与密码只在在线管理模式）。
// 顶栏下边缘挂“AI 额度细线”（只在线管理模式、公司身份；与“AI 会员”页同一判断：平台管理员、保险查看账号不显示）。
import { useContext, useEffect, useId, useState } from 'react'
import type React from 'react'
import { adminApi } from './api'
import PasswordInput from './PasswordInput'
import { Button, Dialog, FormRow, Select, ToastProvider } from './design'
import MyAccount from './account/MyAccount'
import SetPasswordDialog from './account/SetPasswordDialog'
import { readPasswordSettable } from './organizations/companyOpening.api'
import { uiError } from './uiError'
import type { AuthenticatedUser } from './types'
import { PLATFORM_CONTEXT, useCompanyNames } from './companyContext'
import { useMyCompanies, type MyCompany } from './companySelection'
import { PermissionContext } from './PermissionContext'
import { adminPageAllowed } from './AdminSidebar'
import { resetAiQuota } from './aiMembership/aiQuota'
import AiQuotaBar from './aiMembership/AiQuotaBar'

export function PasswordChangeDialog({ open, onClose, onChanged }: { open: boolean; onClose: () => void; onChanged: () => void }) {
  const [currentPassword, setCurrentPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmation, setConfirmation] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const ids = useId().replace(/:/g, '')
  useEffect(() => {
    if (!open) { setCurrentPassword(''); setNewPassword(''); setConfirmation(''); setError(''); setBusy(false) }
  }, [open])
  if (!open) return null
  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setError('')
    if (newPassword.length < 6 || newPassword.length > 1024 || /\s/.test(newPassword)) {
      setError('新密码至少6位，最多1024位，不能含空格')
      return
    }
    if (newPassword === currentPassword) { setError('新密码不能与当前密码相同'); return }
    if (newPassword !== confirmation) { setError('两次输入的新密码不一致'); return }
    setBusy(true)
    try {
      await adminApi.changePassword({ currentPassword, newPassword })
      onChanged()
    } catch (reason) {
      setError(reason instanceof Error && reason.message.includes('AUTH_INVALID_CREDENTIALS') ? '当前密码不正确' : '密码修改失败，请检查密码规则后重试')
    } finally { setBusy(false) }
  }
  return <Dialog open onClose={onClose} title="修改密码" description="修改成功后，所有设备上的管理会话都会退出。" closeLabel="关闭修改密码"
    footer={<><Button onClick={onClose}>取消</Button><Button variant="primary" type="submit" form={`${ids}-form`} loading={busy}>{busy ? '正在修改…' : '修改密码'}</Button></>}>
    <form id={`${ids}-form`} className="password-form" onSubmit={submit} noValidate>
      <FormRow label="当前密码" htmlFor={`${ids}-current`}><PasswordInput id={`${ids}-current`} className="ds-control ds-input" autoFocus value={currentPassword} onChange={(event) => setCurrentPassword(event.target.value)} autoComplete="current-password" /></FormRow>
      <FormRow label="新密码" htmlFor={`${ids}-new`} hint="至少6位，最多1024位，不能含空格。" hintId={`${ids}-new-hint`}><PasswordInput id={`${ids}-new`} className="ds-control ds-input" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} autoComplete="new-password" aria-describedby={`${ids}-new-hint`} /></FormRow>
      <FormRow label="再次输入新密码" htmlFor={`${ids}-confirm`}><PasswordInput id={`${ids}-confirm`} className="ds-control ds-input" value={confirmation} onChange={(event) => setConfirmation(event.target.value)} autoComplete="new-password" /></FormRow>
      {error && <p className="form-error" role="alert">{error}</p>}
    </form>
  </Dialog>
}

/** 本会话最近一次显示的上下文：切页时管理数据还在读，先沿用它，不闪出占位。 */
let lastContext = ''
/** 与 lastContext 对应的公司编号（AI 额度细线跟着顶栏显示的公司走）。 */
let lastCompanyId = ''
/** 本会话账号能否不输旧密码设置登录密码（短信开通的账号）；读到一次就记住。 */
let passwordSettable: boolean | undefined
/** 登出 / 换账号时清掉（App 在清理会话时调用）。 */
export function resetTopbarContext() { lastContext = ''; lastCompanyId = ''; passwordSettable = undefined; resetAiQuota() }

/** 只有一家公司时顶栏左侧的文字：“公司：名称”。 */
export const contextLabel = (context: string) => (context ? `公司：${context}` : '')

export default function AdminTopbar({ user, context, companyId = '', platformAdmin, selectedCompanyId = '', companies = [], onSelectCompany, holdPrevious = false, onLogout, onPasswordChanged, onNotice, onOpenAiMembership }: {
  user: Pick<AuthenticatedUser, 'displayName'>
  /** 左侧上下文：公司名；平台管理员在平台页面为“全部公司”；取不到公司名时为空字符串（显示中性占位）。 */
  context: string
  platformAdmin: boolean
  /** 当前公司；还没定下来时为空字符串。 */
  selectedCompanyId?: string
  /** 可选的公司（useCompanyChoice 的 options）。 */
  companies?: readonly MyCompany[]
  /** 选了另一家公司。不传时（独立接入页）只显示公司名。 */
  onSelectCompany?: (companyId: string) => void
  /** 管理数据还在读（切页中）：先沿用上一次显示的上下文。 */
  holdPrevious?: boolean
  onLogout: () => Promise<void>
  /** 修改密码成功（所有会话已退出）后清理本页登录状态。 */
  onPasswordChanged: () => void
  /** 退出失败等提示。 */
  onNotice?: (message: string) => void
  /** 顶栏显示的公司对应的编号（companyContext.topbarCompany 算出的 id）；AI 额度细线按它取数，为空时不显示细线。 */
  companyId?: string
  /** 细线说明里“查看额度”：外壳传入切页函数（参数 = 细线那家公司的编号）；不传时整页跳到 AI 会员页。 */
  onOpenAiMembership?: (companyId: string) => void
}) {
  const [passwordOpen, setPasswordOpen] = useState(false)
  const [settingPassword, setSettingPassword] = useState(false)
  const [toastHost, setToastHost] = useState(false)
  const [accountOpen, setAccountOpen] = useState(false)
  const online = adminApi.mode === 'api'
  // 公司身份才显示 AI 额度细线：与“AI 会员”页同一判断（平台超管、保险查看账号不放行）
  const access = useContext(PermissionContext)
  const quotaBar = online && adminPageAllowed('ai-membership', access, platformAdmin)
  const [settable, setSettable] = useState(passwordSettable === true)
  // 短信开通的账号（/me 的 password_settable）显示“设置登录密码”，不需要旧密码；读不到就按原样显示“修改密码”
  useEffect(() => {
    if (!online) return
    if (passwordSettable !== undefined) { setSettable(passwordSettable); return }
    let active = true
    void (async () => {
      try { const value = await readPasswordSettable(); passwordSettable = value; if (active) setSettable(value) } catch { /* 读不到时不显示 */ }
    })()
    return () => { active = false }
  }, [online])
  useCompanyNames() // 公司名读到时重新渲染
  const { state } = useMyCompanies()
  const platformPage = context === PLATFORM_CONTEXT
  const held = holdPrevious && !context && Boolean(lastContext)
  const shown = held ? lastContext : context
  const shownCompany = held ? lastCompanyId : companyId
  if (context && !platformPage && !holdPrevious) { lastContext = context; lastCompanyId = companyId }
  const selected = companies.some(company => company.organization_id === selectedCompanyId) ? selectedCompanyId : ''
  const choosing = Boolean(onSelectCompany) && companies.length > 1 && (Boolean(selected) || !holdPrevious)
  const loading = !shown && online && state === 'loading'
  return <>
    <header className="topbar">
      <div className="context">{platformPage
        ? <Select label="公司" fieldClassName="topbar-company" value={PLATFORM_CONTEXT} options={[{ value: PLATFORM_CONTEXT, label: PLATFORM_CONTEXT }]} disabled />
        : choosing
          ? <Select label="公司" fieldClassName="topbar-company" value={selected} placeholder={selected ? undefined : '请选择公司'}
              options={companies.map(company => ({ value: company.organization_id, label: company.name }))} onChange={event => onSelectCompany!(event.target.value)} />
          : shown
            // 公司名前加“公司：”，一眼看出这是当前所在公司；中性占位不加前缀
            ? <strong className="context-name" title={contextLabel(shown)}>{contextLabel(shown)}</strong>
            : <span className="context-name context-name--pending" aria-busy={loading || undefined}>{loading ? '正在读取公司…' : ''}</span>}</div>
      <div className="user-menu">
        <span className="user-name" title={user.displayName}>{user.displayName}</span>
        {online && <Button variant="text" type="button" onClick={() => setAccountOpen(true)}>我的账号</Button>}
        <Button variant="text" type="button" onClick={() => { void onLogout().catch(reason => onNotice?.(`退出失败：${uiError(reason, '退出未完成，请重试。')}`)) }}>退出</Button>
      </div>
      {quotaBar && shownCompany && <AiQuotaBar companyId={shownCompany} companyName={shown} onOpen={onOpenAiMembership} />}
    </header>
    {online && <Dialog open={accountOpen} onClose={() => setAccountOpen(false)} title="我的账号" size="md">
      <MyAccount name={user.displayName} platformAdmin={platformAdmin} passwordSettable={settable}
        onPassword={() => { if (settable) { setToastHost(true); setSettingPassword(true) } else setPasswordOpen(true) }} />
    </Dialog>}
    <PasswordChangeDialog open={passwordOpen} onClose={() => setPasswordOpen(false)} onChanged={onPasswordChanged} />
    {/* 轻提示容器只在用过“设置登录密码”后才挂上（对话框关掉后提示仍要显示），平时不在页面里多放一个提示区 */}
    {toastHost && <ToastProvider><SetPasswordDialog open={settingPassword} onClose={() => setSettingPassword(false)} /></ToastProvider>}
  </>
}
