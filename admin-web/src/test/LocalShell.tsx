import type { ReactNode } from 'react'
import AdminSidebar, { type AdminNavBadges, type AdminPage } from '../AdminSidebar'
import '../shell.css'

// 仅本机开发样张：把页面放进与正式后台相同的外壳（侧栏 + 顶栏 + 页面框架），
// 让人工检查和 scripts/dev/layout_audit.js 版面审计看到的就是线上的结构。
const LONG_USER = '本机演练账号（超长显示名称，用来检查顶栏省略效果）'

export default function LocalShell({ page, title, badges, children }: { page: AdminPage; title: string; badges?: AdminNavBadges; children: ReactNode }) {
  return (
    <div className="app-shell admin-app">
      <a className="skip-link" href="#main">跳到主内容</a>
      <AdminSidebar page={page} badges={badges} onSelect={() => { /* 样张不切页 */ }} footer={<span>本机演练（假数据）</span>} />
      <div className="main-wrap">
        <header className="topbar">
          <div className="context"><span className="context-brand">华海AI农业</span><span aria-hidden="true">/</span><strong title={title}>{title}</strong></div>
          <div className="user-menu"><span className="user-name" title={LONG_USER}>{LONG_USER}</span><button type="button" className="text-button">修改密码</button><button type="button" className="text-button">退出</button></div>
        </header>
        <main id="main" tabIndex={-1}>{children}</main>
      </div>
    </div>
  )
}
