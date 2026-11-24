import type { ReactNode } from 'react'
import AdminSidebar, { type AdminNavBadges, type AdminPage } from '../AdminSidebar'
import AdminTopbar from '../AdminTopbar'
import '../shell.css'

// 仅本机开发样张：把页面放进与正式后台相同的外壳（侧栏 + 顶栏 + 页面框架），
// 让人工检查和 scripts/dev/layout_audit.js 版面审计看到的就是线上的结构。
const LONG_USER = '本机演练账号（超长显示名称，用来检查顶栏省略效果）'
const LONG_COMPANY = '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）'

export default function LocalShell({ page, title, badges, children }: { page: AdminPage; title: string; badges?: AdminNavBadges; children: ReactNode }) {
  return (
    <div className="app-shell admin-app">
      <a className="skip-link" href="#main">跳到主内容</a>
      <AdminSidebar page={page} badges={badges} platformAdmin onSelect={() => { /* 样张不切页 */ }} footer={<span>本机演练（假数据）</span>} />
      <div className="main-wrap">
        {/* 与正式后台同一个顶栏组件；左侧为当前公司（超长名称检查省略） */}
        <AdminTopbar user={{ displayName: LONG_USER }} context={LONG_COMPANY} platformAdmin onLogout={async () => { /* 样张不退出 */ }} onPasswordChanged={() => { /* 样张不改密码 */ }} />
        <main id="main" tabIndex={-1} aria-label={title}>{children}</main>
      </div>
    </div>
  )
}
