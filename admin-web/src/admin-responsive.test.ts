import postcss from 'postcss'

import {readFileSync} from 'node:fs'
const css=readFileSync('src/admin-responsive.css','utf8')
function rulesAt(width:number){
 const root=postcss.parse(css)
 root.walkAtRules('media',rule=>{const match=/max-width:\s*(\d+)px/.exec(rule.params);if(match&&width>Number(match[1]))rule.remove();else rule.replaceWith(...(rule.nodes??[]))})
 return root.toString()
}
function fixture(width:number){
 const style=document.createElement('style');style.textContent=rulesAt(width);document.head.append(style)
 document.body.innerHTML='<div class="app-shell"><div class="main-wrap"><main><section class="farm-workspace"><header class="page-title"><h1>公司与生产工作范围管理</h1><button class="primary">保存职责与工作范围</button></header><div class="mutation-grid"><label>公司名称<input></label><label>授权说明<input></label></div><div class="collection-layout"><section>目录</section><article>详情</article></div><div class="table-frame"><table><thead><tr><th>申请人姓名</th><th>处理操作</th></tr></thead><tbody><tr><td>特别长的申请人姓名</td><td><button class="secondary">通过并开通</button></td></tr></tbody></table></div></section></main></div></div><div class="screens-shell"><button style="word-break:break-all">大屏按钮</button></div>'
 return style
}
afterEach(()=>{document.body.innerHTML='';document.head.querySelectorAll('style').forEach(style=>style.remove())})
it('统一样式全部限定后台外壳，不添加破坏隐藏或整页遮挡溢出的规则',()=>{
 expect(css.length).toBeGreaterThan(500);expect(css).toContain('.app-shell')
 const root=postcss.parse(css);root.walkRules(rule=>expect(rule.selector).toMatch(/^\.app-shell(?:\s|>|:)/))
 root.walkDecls(decl=>{expect(decl.prop==='word-break'&&decl.value==='break-all').toBe(false);expect(decl.prop==='overflow-x'&&decl.value==='hidden').toBe(false);expect(decl.prop==='display').toBe(false)})
})
it.each([1440,1280,1024,768,390])('%i宽度的DOM规则保留按钮文字、内容收缩及表格局部滚动（不计算像素布局）',width=>{
 fixture(width)
 expect(getComputedStyle(document.querySelector('.app-shell main section')!).minInlineSize).toBe('0')
 expect(getComputedStyle(document.querySelector('.app-shell .primary')!).wordBreak).toBe('keep-all')
 expect(getComputedStyle(document.querySelector('.app-shell .primary')!).overflowWrap).toBe('break-word')
 expect(getComputedStyle(document.querySelector('.table-frame')!).overflowX).toBe('auto')
 expect(getComputedStyle(document.querySelector('th')!).whiteSpace).toBe('nowrap')
 const columns=getComputedStyle(document.querySelector('.mutation-grid')!).gridTemplateColumns
 expect(columns).toBe(width<=480?'minmax(0, 1fr)':'repeat(auto-fit, minmax(min(100%, 240px), 1fr))')
 if(width<=1024)expect(getComputedStyle(document.querySelector('.collection-layout')!).gridTemplateColumns).toBe('minmax(0, 1fr)')
 expect(getComputedStyle(document.querySelector('.screens-shell button')!).wordBreak).toBe('break-all')
})

it('真实外main抽屉和topbar长用户名也覆盖，保留大屏边界',()=>{
 fixture(390)
 const shell=document.querySelector('.app-shell')!
 shell.insertAdjacentHTML('beforeend','<div class="drawer-layer"><aside class="evidence-drawer"><header class="drawer-head"><h2>后台通用详情</h2></header><form class="mutation-grid"><label>配置范围<input></label></form><button class="primary">保存本次完整配置</button></aside></div><section class="password-dialog"><form class="mutation-grid"><label>密码<input></label></form></section>')
 document.querySelector('.main-wrap')!.insertAdjacentHTML('afterbegin','<header class="topbar"><div class="user-menu"><span>'+ 'A'.repeat(128) +'</span><button>退出</button></div></header>')
 expect(getComputedStyle(document.querySelector('.evidence-drawer .primary')!).wordBreak).toBe('keep-all')
 expect(getComputedStyle(document.querySelector('.evidence-drawer .mutation-grid')!).gridTemplateColumns).toBe('minmax(0, 1fr)')
 expect(getComputedStyle(document.querySelector('.password-dialog .mutation-grid')!).gridTemplateColumns).toBe('minmax(0, 1fr)')
 expect(getComputedStyle(document.querySelector('.evidence-drawer')!).paddingInlineStart || getComputedStyle(document.querySelector('.evidence-drawer')!).paddingLeft || getComputedStyle(document.querySelector('.evidence-drawer')!).padding).toMatch(/^(16px|var\(--sp-16\))$/) // 间距已令牌化：jsdom 不解析 var()，--sp-16 = 16px
 const name=getComputedStyle(document.querySelector('.user-menu>span')!)
 expect(name.minInlineSize).toBe('0');expect(name.overflowWrap).toBe('anywhere');expect(name.whiteSpace).toBe('normal');expect(name.flexShrink).toBe('1')
})

it('账号角色标签保留整个中文词组，由表格外框承担窄列滚动',()=>{
 fixture(768);document.querySelector('.table-frame')!.classList.add('user-table');document.querySelector('td')!.insertAdjacentHTML('beforeend','<div class="user-role-tags"><span>只读用户</span></div><div class="user-identity"><div><strong>全局-verylongname</strong></div></div>')
 const pill=getComputedStyle(document.querySelector('.user-role-tags>span')!)
 expect(pill.whiteSpace).toBe('nowrap');expect(pill.wordBreak).toBe('keep-all');expect(getComputedStyle(document.querySelector('.user-table')!).position).toBe('relative');expect(getComputedStyle(document.querySelector('.user-identity strong')!).wordBreak).toBe('keep-all')
})

it('真实详情头像、长姓名和状态同行时允许资料盒收缩并换行',()=>{
 fixture(390);document.querySelector('.app-shell')!.insertAdjacentHTML('beforeend','<aside class="evidence-drawer"><div class="user-editor-identity"><span class="user-avatar">全</span><div><strong>全局-'+ 'a'.repeat(50) +'</strong><span>长登录名</span></div><span class="user-status">已启用</span></div></aside>')
 expect(getComputedStyle(document.querySelector('.user-editor-identity')!).flexWrap).toBe('wrap')
 expect(getComputedStyle(document.querySelector('.user-editor-identity>div')!).minInlineSize).toBe('0')
 expect(getComputedStyle(document.querySelector('.user-editor-identity strong')!).overflowWrap).toBe('anywhere')
})
