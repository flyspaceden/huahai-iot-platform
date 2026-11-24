/*
 * 版面审计矩阵的页内状态脚本（由 layout_audit_matrix.mjs 注入，依赖已注入的 layoutAudit）。
 * window.__runStates(name) 依次进入该样张的各个状态（页签、抽屉、对话框、手机导航……），每个状态跑一次
 * layoutAudit，返回 [{ label, n, detail }]。n = overflowing + clippedNoTitle + overlaps + pageScrollX。
 */
(function () {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms))
  if (!document.getElementById('audit-no-anim')) {
    // 关掉动画/过渡：抽屉滑入的中间帧会被误报为溢出
    const style = document.createElement('style')
    style.id = 'audit-no-anim'
    style.textContent = '*,*::before,*::after{animation:none!important;transition:none!important}'
    document.head.append(style)
  }
  const text = el => (el.textContent || '').replace(/\s+/g, ' ').trim()
  const matches = (el, match) => {
    const t = text(el), a = el.getAttribute('aria-label') || ''
    return typeof match === 'string' ? t === match || a === match : match.test(t) || match.test(a)
  }
  const visibleEl = el => !!el && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden'
  const find = (match, root = document, sel = 'button, [role=tab], a') => [...root.querySelectorAll(sel)].find(el => visibleEl(el) && matches(el, match))
  const findAll = (match, root = document, sel = 'button, [role=tab], a') => [...root.querySelectorAll(sel)].filter(el => visibleEl(el) && matches(el, match))
  async function waitFor(fn, timeout = 4000) {
    const end = Date.now() + timeout
    for (;;) { const v = fn(); if (v) return v; if (Date.now() > end) return null; await sleep(80) }
  }
  async function click(match, root, wait = 500) {
    const el = typeof match === 'object' && match && match.nodeType === 1 ? match : await waitFor(() => find(match, root))
    if (!el) throw new Error('找不到按钮：' + match)
    el.click()
    await sleep(wait)
    return el
  }
  function setVal(input, value) {
    const proto = input instanceof HTMLSelectElement ? HTMLSelectElement.prototype : input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(input, value)
    input.dispatchEvent(new Event(input instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }))
  }
  const overlay = () => [...document.querySelectorAll('[role=dialog], [role=alertdialog], dialog[open]')].filter(visibleEl).pop()
  async function closeOverlay() {
    for (let i = 0; i < 3; i += 1) {
      const d = overlay()
      if (!d) return
      const close = d.querySelector('.ds-overlay__close') || [...d.querySelectorAll('button')].find(b => /^(关闭|取消|返回)/.test(b.getAttribute('aria-label') || text(b)))
      if (close) close.click()
      else { d.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); d.dispatchEvent(new Event('cancel')) }
      await sleep(300)
    }
  }

  const short = s => String(s).replace(/^.*?((?:\S+ > ){0,2}\S+)$/, '$1')
  function audit(label) {
    const r = window.layoutAudit()
    const n = r.overflowing.length + r.clippedNoTitle.length + r.overlaps.length + (r.pageScrollX ? 1 : 0)
    const detail = n ? {
      o: r.overflowing.slice(0, 4).map(x => short(x.selector) + ' | ' + x.text.slice(0, 40)),
      c: r.clippedNoTitle.slice(0, 4).map(x => short(x.selector) + ' | ' + x.text.slice(0, 40)),
      v: r.overlaps.slice(0, 4).map(x => short(x.a) + ' ⟷ ' + short(x.b) + ' | ' + x.text.slice(0, 60)),
      counts: [r.overflowing.length, r.clippedNoTitle.length, r.overlaps.length], x: r.pageScrollX,
    } : undefined
    return { label, n, detail }
  }

  /**
   * 公司级新页面的页面网格（.board）是否已生效：直达预警列表 / 提醒设置时如果样式没加载，
   * 页面各块会贴在一起（布局审计本身不报间距问题），这里单独记一条。
   */
  function boardGrid(label) {
    const board = document.querySelector('main .board')
    if (!board) return { label: label + ' 没有 .board', n: 1, detail: { c: ['页面没有 .board 容器'] } }
    const style = getComputedStyle(board)
    const ok = style.display === 'grid' && parseFloat(style.rowGap) > 0
    return { label: label + ' .board 网格', n: ok ? 0 : 1, detail: ok ? undefined : { c: [`display=${style.display} row-gap=${style.rowGap}`] } }
  }

  /** 每个标签页依次点开并审计（只点当前可见的、未禁用的页签）。 */
  async function eachTab(out, prefix, root = document, wait = 600) {
    const tabs = [...root.querySelectorAll('[role=tab]')].filter(t => visibleEl(t) && !t.disabled && t.getAttribute('aria-disabled') !== 'true')
    const names = tabs.map(text)
    for (const name of names) {
      const tab = [...root.querySelectorAll('[role=tab]')].find(t => visibleEl(t) && text(t) === name)
      if (!tab) continue
      tab.click(); await sleep(wait)
      out.push(audit(prefix + '页签:' + name))
    }
    return names
  }

  /** 后台外壳：手机宽度打开导航抽屉，桌面宽度切换侧栏固定/收起。 */
  async function shell(out) {
    // 分层侧栏：把收起的一级分组与三级（运维工具、高级）全部展开后审计
    const expandAll = async label => {
      const heads = [...document.querySelectorAll('.admin-nav-group-head[aria-expanded="false"], .admin-nav-sub-head[aria-expanded="false"]')].filter(visibleEl)
      if (!heads.length) return
      for (const head of heads) head.click()
      await sleep(300); out.push(audit(label))
    }
    // 窄栏：点一级图标弹出该组页面（选有三级的“设备”），审计后按 Esc 关闭
    const flyout = async label => {
      const icons = [...document.querySelectorAll('.admin-nav-rail-icon')].filter(visibleEl)
      const icon = icons.find(b => b.getAttribute('title') === '设备') || icons[0]
      if (!icon) return
      icon.click(); await sleep(400); out.push(audit(label))
      const open = document.querySelector('.admin-nav-flyout')
      if (open) { open.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })); await sleep(200) }
    }
    const trigger = document.querySelector('.admin-nav-mobile-trigger')
    if (trigger && getComputedStyle(trigger).display !== 'none') {
      trigger.click(); await sleep(400); out.push(audit('手机导航打开'))
      await expandAll('手机导航：全部分组展开')
      document.querySelector('.admin-nav-scrim')?.click(); await sleep(300)
      return
    }
    const toggle = document.querySelector('.admin-nav-toggle')
    if (toggle && getComputedStyle(toggle).display !== 'none') {
      await expandAll('侧栏：全部分组展开')
      toggle.click(); await sleep(400); out.push(audit('侧栏切换1'))
      await flyout('窄栏弹出：设备')
      toggle.click(); await sleep(400); out.push(audit('侧栏切换2'))
      return
    }
    // ≤1100：始终窄栏
    await flyout('窄栏弹出：设备')
  }

  /** 在弹层里审计，并把其中的页签也逐个点开。 */
  async function overlayStates(out, label, opener, wait = 700) {
    try { await opener() } catch (error) { out.push({ label: label + '（打不开：' + error.message + '）', n: 1 }); return }
    await sleep(wait)
    const d = overlay()
    if (!d) { out.push({ label: label + '（没有弹层）', n: 1 }); return }
    d.querySelectorAll('details').forEach(x => { x.open = true })
    await sleep(150)
    out.push(audit(label))
    if (d.querySelector('[role=tab]')) await eachTab(out, label + ' ', d)
    await closeOverlay()
  }

  const h = { sleep, find, findAll, click, setVal, waitFor, audit, eachTab, shell, overlay, closeOverlay, overlayStates, text, visibleEl }
  window.__auditHelpers = h
  const states = window.__states = window.__states || {}

  states.main = async () => {
    const out = []
    document.querySelectorAll('details').forEach(x => { x.open = false })
    out.push(audit('页面'))
    if (document.querySelector('details')) {
      document.querySelectorAll('details').forEach(x => { x.open = true }); await sleep(200)
      out.push(audit('展开全部 details'))
      document.querySelectorAll('details').forEach(x => { x.open = false })
    }
    await eachTab(out, '')
    await shell(out)
    return out
  }

  /** 点开第一个匹配的按钮：出现弹层就审计弹层（含页签）后关闭，否则审计页面。 */
  async function tryOpen(out, label, match, root = document, wait = 700) {
    const el = await waitFor(() => find(match, root), 2500)
    if (!el) { out.push({ label: label + '（找不到 ' + match + '）', n: 1 }); return false }
    el.click(); await sleep(wait)
    const d = overlay()
    if (d) {
      d.querySelectorAll('details').forEach(x => { x.open = true }); await sleep(150)
      out.push(audit(label))
      if (d.querySelector('[role=tab]')) await eachTab(out, label + ' ', d)
      await closeOverlay()
    } else out.push(audit(label))
    return true
  }
  h.tryOpen = tryOpen

  async function pickOption(select, index = 1, wait = 900) {
    if (!select || select.options.length <= index) return false
    setVal(select, select.options[index].value); await sleep(wait)
    return true
  }
  const selectByLabel = label => [...document.querySelectorAll('select')].find(s => visibleEl(s) && (s.getAttribute('aria-label') === label || (s.labels && s.labels[0] && text(s.labels[0]).startsWith(label))))

  states.design = async () => {
    const out = [audit('页面')]
    for (const name of ['加载中', '空', '出错', '有数据']) { await click(name, document, 300); out.push(audit('表格:' + name)) }
    await tryOpen(out, '对话框', '恢复默认值（全部指标）')
    const row = document.querySelector('.ds-table tbody tr')
    if (row) { row.click(); await sleep(600); out.push(audit('抽屉')); await closeOverlay() }
    await click('保存提醒设置', document, 1600); out.push(audit('提示条'))
    return out
  }

  states.shell = async () => {
    const out = [audit('登录')]
    // 演示账号密码已预填；登录不再有验证器步骤
    await click('登录并进入', document, 1800)
    await waitFor(() => document.querySelector('nav button'), 6000)
    out.push(audit('运营总览'))
    await shell(out)
    // 演示模式完整后台：逐个导航入口
    const entries = [...document.querySelectorAll('nav button')].map(b => b.getAttribute('aria-label') || text(b)).filter(Boolean)
    const mobile = () => { const t = document.querySelector('.admin-nav-mobile-trigger'); return t && getComputedStyle(t).display !== 'none' ? t : null }
    for (const name of entries) {
      const trigger = mobile(); if (trigger) { trigger.click(); await sleep(300) }
      const b = [...document.querySelectorAll('nav button')].find(x => (x.getAttribute('aria-label') || text(x)) === name)
      if (!b) continue
      b.click(); await sleep(1300)
      if (mobile()) document.querySelector('.admin-nav-scrim')?.click(), await sleep(200)
      out.push(audit('演示页:' + name))
    }
    return out
  }

  states.pond = async () => {
    const out = []
    await waitFor(() => document.querySelector('.board-pond__open'), 5000)
    await eachTab(out, '', document.querySelector('main'))
    await click('塘', document.querySelector('main'), 400)
    await overlayStates(out, '塘详情抽屉', async () => document.querySelector('.board-pond__open').click())
    document.querySelector('.board-pond__open').click(); await sleep(600)
    await tryOpen(out, '转塘对话框', '转塘', overlay())
    await closeOverlay()
    for (const name of ['喂料', '死鱼', '捕捞', '放苗', '已在养，期初建账']) await tryOpen(out, name + '对话框', name, document.querySelector('main'))
    await shell(out)
    return out
  }

  states.device = async () => {
    const out = []
    const main = document.querySelector('main')
    await waitFor(() => find('报修', main), 5000)
    await eachTab(out, '', main)
    await click(/^设备/, main, 400)
    const check = document.querySelector('.ds-check input')
    if (check) { check.click(); await sleep(400); out.push(audit('只看有问题')); check.click(); await sleep(300) }
    // 筛选：手机宽度下先展开“筛选”；基地分组、状态卡、只看探头、没有结果
    const toggle = main.querySelector('.device-filters__toggle')
    if (visibleEl(toggle)) { out.push(audit('筛选折叠')); toggle.click(); await sleep(300); out.push(audit('筛选展开')) }
    if (await pickOption(selectByLabel('基地'), 1, 500)) { out.push(audit('筛选：选了基地')); await pickOption(selectByLabel('塘口'), 1, 500); out.push(audit('筛选：选了塘口')); await pickOption(selectByLabel('基地'), 0, 400) }
    else out.push({ label: '筛选：基地（找不到）', n: 1 })
    const offline = [...main.querySelectorAll('.device-status')].find(b => /^离线/.test(b.getAttribute('aria-label') || ''))
    if (offline) { offline.click(); await sleep(400); out.push(audit('状态卡筛选：离线')); offline.click(); await sleep(300) }
    else out.push({ label: '状态卡（找不到）', n: 1 })
    const probes = find('探头', main, '[role=radio]')
    if (probes) { probes.click(); await sleep(400); out.push(audit('类型：只看探头')); find('全部', main, '[role=radio]')?.click(); await sleep(300) }
    const search = [...main.querySelectorAll('input[type=search]')].find(visibleEl)
    if (search) {
      setVal(search, '没有这个设备'); await sleep(400); out.push(audit('筛选后没有设备'))
      await click('清除筛选', main, 400)
    } else out.push({ label: '搜索（找不到）', n: 1 })
    if (visibleEl(toggle)) { toggle.click(); await sleep(300) }
    await tryOpen(out, '报修对话框', '报修', main)
    await tryOpen(out, '换塘对话框', '换塘', main)
    // 探头换塘：选同一基地的目标塘、目标塘里的盒子、地址
    const probeMove = [...main.querySelectorAll('button')].find(b => visibleEl(b) && /^换塘：探头/.test(b.getAttribute('aria-label') || ''))
    if (probeMove) {
      probeMove.click(); await sleep(900)
      const d = overlay()
      if (d) {
        out.push(audit('探头换塘对话框'))
        const unit = [...d.querySelectorAll('select')].find(x => x.labels && x.labels[0] && /换到哪口塘/.test(text(x.labels[0])))
        if (unit && await pickOption(unit, 1, 500)) out.push(audit('探头换塘：已选目标塘'))
        const go = [...d.querySelectorAll('button')].find(b => text(b) === '确认换塘')
        if (go) { go.click(); await sleep(500); out.push(audit('探头换塘：校验提示')) }
        await closeOverlay()
      } else out.push({ label: '探头换塘（没有弹层）', n: 1 })
    }
    // 盒子换塘：探头默认跟着走；取消勾选一只留在原塘；分步进度（样张第一次换盒子被拒）→ 重试 → 完成提示
    const boxMove = [...main.querySelectorAll('button')].find(b => visibleEl(b) && (b.getAttribute('aria-label') || '') === '换塘：盒子 · 1 号盒')
    if (boxMove) {
      boxMove.click(); await sleep(900)
      const d = overlay()
      if (d) {
        out.push(audit('盒子换塘对话框（探头跟着走）'))
        const unit = [...d.querySelectorAll('select')].find(x => x.labels && x.labels[0] && /搬到哪口塘/.test(text(x.labels[0])))
        await pickOption(unit, 1, 300)
        const probe = d.querySelector('.device-move__probe input[type=checkbox]')
        if (probe) {
          probe.click(); await sleep(600)
          const box = [...d.querySelectorAll('.device-move__stay select')].find(x => x.labels && x.labels[0] && /接到哪个盒子/.test(text(x.labels[0])))
          if (box && !box.value) await pickOption(box, 1, 500)
          out.push(audit('盒子换塘：一只探头留在原塘'))
        }
        const go = [...d.querySelectorAll('button')].find(b => text(b) === '确认换塘')
        if (go) {
          go.click()
          const failed = await waitFor(() => [...(overlay()?.querySelectorAll('button') || [])].find(b => text(b) === '重试剩下的步骤'), 6000)
          out.push(audit(failed ? '盒子换塘：进度（换盒子没成功）' : '盒子换塘：进度'))
          if (failed) { failed.click(); await waitFor(() => !overlay(), 6000); await sleep(400); out.push(audit('盒子换塘：完成提示')) }
        }
        await closeOverlay()
      } else out.push({ label: '盒子换塘（没有弹层）', n: 1 })
    }
    // 盒子拆回 / 报废：“更多”菜单、拆回与报废两个确认对话框（报废含有维修单的提示、未勾选确认的校验）、
    // 已拆回盒子的“装到塘”、打开“显示已报废”后的灰显行
    const more = [...main.querySelectorAll('button')].find(b => visibleEl(b) && /^更多操作：盒子 · 东区/.test(b.getAttribute('aria-label') || ''))
    if (more) {
      const pick = async name => {
        more.click(); await sleep(300)
        const item = [...main.querySelectorAll('[role=menuitem]')].find(b => visibleEl(b) && text(b) === name)
        if (item) { item.click(); await sleep(700) }
        return item
      }
      more.click(); await sleep(300); out.push(audit('盒子“更多”菜单'))
      more.click(); await sleep(200)
      if (await pick('拆回')) { out.push(overlay() ? audit('拆回对话框') : { label: '拆回（没有弹层）', n: 1 }); await closeOverlay() }
      if (await pick('报废')) {
        const d = overlay()
        if (d) {
          out.push(audit('报废对话框（有未完成维修单）'))
          const box = [...d.querySelectorAll('textarea')][0]
          if (box) { box.focus(); document.execCommand?.('insertText', false, '盒子烧坏，已换新盒子') }
          const go = [...d.querySelectorAll('button')].find(b => text(b) === '确认报废')
          if (go) { go.click(); await sleep(400); out.push(audit('报废：校验提示')) }
          await closeOverlay()
        } else out.push({ label: '报废（没有弹层）', n: 1 })
      }
    } else out.push({ label: '盒子“更多”（找不到按钮）', n: 1 })
    await tryOpen(out, '装到塘对话框（已拆回的盒子）', /^装到塘：/, main)
    const scrapped = [...main.querySelectorAll('.ds-check')].find(l => /显示已报废/.test(text(l)))
    if (scrapped) {
      scrapped.querySelector('input')?.click(); await sleep(900); out.push(audit('显示已报废'))
      scrapped.querySelector('input')?.click(); await sleep(500)
    } else out.push({ label: '显示已报废（找不到开关）', n: 1 })
    await click(/^维修单/, main, 500)
    await tryOpen(out, '完成维修对话框', '完成维修', main)
    await shell(out)
    return out
  }

  // 加探头引导（gateway-local.html?p=add-probe，假数据）：选塘 → 选盒子 → 加探头（原流程）→ 确认收到数据 → 完成
  // 引导里“公司 / 基地 / 塘口”这一行要在步骤条下面左对齐（不缩成内容宽度居中）
  function scopeAligned(label) {
    const steps = document.querySelector('.install-steps'), scope = document.querySelector('.install-guide .station-scope, .install-wizard .station-scope')
    if (!steps || !scope) return audit(label)
    const a = steps.getBoundingClientRect(), b = scope.getBoundingClientRect(), result = audit(label)
    if (Math.abs(a.left - b.left) > 2 || b.top < a.bottom - 1) return { ...result, n: (result.n || 0) + 1, detail: { scopeLeft: Math.round(b.left), stepsLeft: Math.round(a.left), scopeTop: Math.round(b.top), stepsBottom: Math.round(a.bottom) } }
    return result
  }

  states.addProbe = async () => {
    const out = [audit('选塘（未选）')]
    const base = await waitFor(() => selectByLabel('基地'), 5000)
    if (base && !base.value) await pickOption(base, 1, 1200)
    const pond = await waitFor(() => selectByLabel('当前塘口'), 5000)
    if (pond) { await waitFor(() => pond.options.length > 1, 4000); await pickOption(pond, 1, 1500) }
    out.push(scopeAligned('已选塘：选盒子（范围已选，左对齐）'))
    const box = await waitFor(() => selectByLabel('盒子'), 4000)
    if (box && !box.value) await pickOption(box, 1, 600)
    if (find('下一步：加探头')) {
      await click('下一步：加探头', document, 2500)
      out.push(audit('加探头（嵌入接入新传感器）'))
      if (await waitFor(() => find('下一步：确认收到数据'), 5000)) {
        await click('下一步：确认收到数据', document, 2500)
        out.push(audit('确认收到数据'))
        // 等数据的探头旁“当场读一次”（样张配置待同步：给出“还没有应用最新的采集配置”）
        const read = await waitFor(() => [...document.querySelectorAll('button')].find(b => visibleEl(b) && /^当场读一次：/.test(b.getAttribute('aria-label') || '')), 4000)
        if (read) { read.click(); await waitFor(() => document.querySelector('.install-data__item section[aria-label^="当场读一次"]'), 4000); await sleep(400); out.push(audit('确认收到数据：探头行“当场读一次”')) }
        if (await waitFor(() => find('完成'), 4000)) { await click('完成', document, 500); out.push(audit('完成')) }
      }
    }
    await shell(out)
    return out
  }

  // 现场接探头修复（2026-11-23）：
  // ① 本机有上次的进度：二选一卡片 →“加一只新探头”后第 1 步（按上次的盒子预填）
  states.addProbeResume = async () => {
    const out = []
    const card = await waitFor(() => document.querySelector('[aria-label="上次加探头还没做完"]'), 6000)
    out.push(card ? audit('二选一：继续上次 / 加一只新探头') : { label: '二选一卡片（没有出现）', n: 1 })
    if (card) {
      const fresh = [...card.querySelectorAll('button')].find(b => /^加一只新探头/.test(text(b)))
      const boxKnown = /直接给/.test(text(fresh || document.body))
      if (fresh && boxKnown) { fresh.click(); await waitFor(() => document.querySelector('[aria-label="当前盒子"]'), 6000); await sleep(1500); out.push(audit('加一只新探头：盒子已知，直接到加探头（写明当前盒子）')) }
      else if (fresh) { fresh.click(); await waitFor(() => selectByLabel('盒子'), 5000); await sleep(600); out.push(scopeAligned('加一只新探头：第 1 步已预填')) }
    }
    await shell(out)
    return out
  }
  // ② 设备中心“查看为什么没数据”：让盒子当场读一次（样张按 diag 给出 有回应 / 没回应 / 盒子不在线 / 配置未生效）
  states.addProbeCheck = async () => {
    const out = []
    const region = await waitFor(() => document.querySelector('section[aria-label^="当场读一次"]'), 8000)
    if (!region) return [{ label: '当场读一次（没有出现）', n: 1 }]
    const done = /探头有回应|探头没有回应|盒子没有回应|还没有应用最新的采集配置|被停用了/
    const settled = await waitFor(() => done.test(text(region)) && !/正在等回复|正在核对盒子配置/.test(text(region)), 9000)
    const kind = (text(region).match(done) || ['未出结果'])[0]
    out.push(settled ? audit('当场读一次：' + kind) : { label: '当场读一次（没有出结果）', n: 1, detail: text(region).slice(0, 200) })
    const raw = region.querySelector('details')
    if (raw) { raw.open = true; await sleep(200); out.push(audit('当场读一次：展开原始报文')); raw.open = false }
    await shell(out)
    return out
  }
  // ③ “检查连接”：盒子还没有任何采集配置 / 配置未同步时的提示（不是报错）
  states.probeNotice = async () => {
    const out = []
    const pond = selectByLabel('当前塘口')
    if (pond && !pond.value) { await waitFor(() => pond.options.length > 1, 4000); await pickOption(pond, 1, 1500) }
    const button = await waitFor(() => find('检查连接'), 6000)
    if (!button) return [{ label: '检查连接（没有按钮）', n: 1 }]
    out.push(audit('检查连接（点之前）'))
    button.click()
    const notice = await waitFor(() => document.querySelector('[aria-label="还不能检查连接"]'), 6000)
    out.push(notice ? audit(/还没有任何采集配置/.test(text(notice)) ? '提示：还没有任何采集配置（开始接入）' : '提示：配置还没同步（传感器采集配置入口）') : { label: '检查连接提示（没有出现）', n: 1 })
    await shell(out)
    return out
  }
  // ④ 加盒子第 2 步选串口：点之前的提示 → 取消了选择窗口（样张一律 NotFoundError）→ 排查清单
  states.wizardSerial = async () => {
    const out = []
    const base = await waitFor(() => selectByLabel('基地'), 4000)
    if (base) await pickOption(base, 1, 1200)
    const pond = await waitFor(() => selectByLabel('当前塘口'), 4000)
    if (pond) { await waitFor(() => pond.options.length > 1, 4000); await pickOption(pond, 1, 1500) }
    if (find('下一步：连接盒子')) await click('下一步：连接盒子', document, 1500)
    const draft = [...document.querySelectorAll('.install-resume__list li')].find(li => /等待连接盒子/.test(text(li)))
    if (!draft) return [...out, { label: '没有“等待连接盒子”的登记', n: 1 }]
    draft.querySelector('button').click(); await sleep(1500)
    const connect = await waitFor(() => find('连接盒子'), 4000)
    out.push(audit('连接盒子：选串口前的提示'))
    if (connect && !connect.disabled) {
      connect.click()
      const help = await waitFor(() => document.querySelector('[aria-label="没有选到盒子的串口"]'), 5000)
      out.push(help ? audit('连接盒子：没选到串口（排查清单）') : { label: '没选到串口的排查清单（没有出现）', n: 1 })
    } else out.push({ label: '“连接盒子”按钮不可用（样张）', n: 1 })
    await shell(out)
    return out
  }

  states.people = async () => {
    const out = []
    const main = document.querySelector('main')
    await waitFor(() => find('改职责和塘', main), 5000)
    out.push(audit('成员与申请'))
    const search = main.querySelector('input[type=search]')
    if (search) { setVal(search, '没有这个人'); await sleep(300); out.push(audit('搜索无结果')); setVal(search, ''); await sleep(300) }
    await tryOpen(out, '通过申请对话框', '通过', main)
    await tryOpen(out, '不通过对话框', '不通过', main)
    await tryOpen(out, '改职责和塘对话框', '改职责和塘', main, 1000)
    // 个人调整抽屉：初始 → 打开一项（多给高亮 + 底部摘要）→ 进阶 / 运维
    const adjust = await waitFor(() => find('个人调整', main), 2500)
    if (adjust) {
      adjust.click(); await sleep(900)
      const d = overlay()
      out.push(audit('个人调整抽屉'))
      const off = d && [...d.querySelectorAll('button[role=switch][aria-checked=false]:not(:disabled)')].find(visibleEl)
      if (off) { off.click(); await sleep(250); out.push(audit('个人调整：多给一项')) }
      for (const tier of ['进阶', '运维']) { const t = d && find(tier, d, '[role=radio]'); if (t) { t.click(); await sleep(250); out.push(audit('个人调整：' + tier)) } }
      await closeOverlay()
    } else out.push({ label: '个人调整（找不到入口）', n: 1 })
    await click('停用', main, 900); out.push(audit('停用后提示'))
    await shell(out)
    return out
  }

  states.organizations = async () => {
    const out = [audit('列表')]
    // 开通公司抽屉：空表单 → 手机号校验提示 → 完成卡片
    await click('开通公司', document, 400); out.push(audit('开通公司抽屉'))
    const drawer = overlay()
    const field = label => [...(drawer || document).querySelectorAll('.ds-field')].find(f => text(f.querySelector('label') || f).startsWith(label))?.querySelector('input')
    const nameInput = field('公司名称'), adminInput = field('超级管理员姓名'), phoneInput = field('超级管理员手机号')
    if (nameInput && adminInput && phoneInput) {
      setVal(nameInput, '阳江永兴水产养殖专业合作社（东区高位池与育苗车间联合运营公司）'); setVal(adminInput, '欧阳·买买提江·司马长风（东区夜班技术负责人）'); setVal(phoneInput, '1380000')
      phoneInput.dispatchEvent(new FocusEvent('focusout', { bubbles: true })); phoneInput.blur(); await sleep(200)
      out.push(audit('开通公司：手机号校验提示'))
      setVal(phoneInput, '13800000000'); await sleep(100)
      await click('开通', drawer, 900)
      if (await waitFor(() => find('继续开通下一家'), 3000)) out.push(audit('开通公司：完成卡片'))
      else out.push({ label: '开通公司：没有出现完成卡片', n: 1 })
    } else out.push({ label: '开通公司抽屉：缺少输入框', n: 1 })
    await closeOverlay()
    // 超级管理员抽屉：名单 → 添加表单 → 完成卡片
    const sa = await waitFor(() => find('超级管理员', document.querySelector('.org-page table') || document))
    if (sa) {
      sa.click(); await sleep(700); out.push(audit('超级管理员抽屉'))
      const add = find('添加超级管理员')
      if (add) {
        add.click(); await sleep(300); out.push(audit('添加超级管理员表单'))
        const d = overlay()
        const inputs = d ? [...d.querySelectorAll('.ds-field input')] : []
        if (inputs.length >= 2) { setVal(inputs[0], '欧阳·买买提江·司马长风（东区夜班技术负责人）'); setVal(inputs[1], '13600002222'); await click('添加', d, 900); if (await waitFor(() => find('继续添加'), 3000)) out.push(audit('添加超级管理员：完成卡片')) }
      }
      await closeOverlay()
    } else out.push({ label: '公司行没有“超级管理员”按钮', n: 1 })
    const more = document.querySelector('.org-more')
    if (more) {
      // 真点“更多”这一行（不直接改 open）：整行可点
      more.querySelector('summary').click(); await sleep(200)
      if (!more.open) out.push({ label: '更多：点击后没有展开', n: 1 })
      more.querySelectorAll('details').forEach(x => { x.open = true }); await sleep(200); out.push(audit('更多展开'))
      more.querySelector('summary').click(); await sleep(150)
    }
    // 公司详情 → 编辑名称（行内表单、校验提示）
    const name = document.querySelector('.org-page .org-link')
    if (name) {
      name.click(); await sleep(400)
      out.push(audit('公司详情'))
      const edit = find('编辑名称')
      if (edit) {
        edit.click(); await sleep(300); out.push(audit('编辑名称表单'))
        const input = document.querySelector('.org-rename input')
        if (input) { setVal(input, '  '); await sleep(100); find('保存名称')?.click(); await sleep(300); out.push(audit('编辑名称：校验提示')) }
        find('取消')?.click(); await sleep(200)
      } else out.push({ label: '公司详情（没有“编辑名称”）', n: 1 })
      find('关闭详情')?.click(); await sleep(200)
    }
    await shell(out)
    return out
  }

  states.permissions = async () => {
    const out = []
    await waitFor(() => find('加入申请'), 5000)
    await click('加入申请', document, 700); out.push(audit('加入申请'))
    await tryOpen(out, '处理申请', '处理申请')
    const status = selectByLabel('申请状态') || [...document.querySelectorAll('select')].find(s => [...s.options].some(o => o.value === 'PROCESSED'))
    if (status) { setVal(status, 'PROCESSED'); await sleep(700); out.push(audit('处理记录')); if (find('查看记录')) await tryOpen(out, '记录对话框', '查看记录'); setVal(status, 'PENDING'); await sleep(500) }
    await click('公司成员与工作范围', document, 800); out.push(audit('公司成员'))
    await click('后台账号与高级授权', document, 800); out.push(audit('后台账号-未选公司'))
    const org = selectByLabel('权限所属公司'); if (org && await pickOption(org, 1, 900)) out.push(audit('后台账号-已选公司'))
    if (find('查看功能权限')) await tryOpen(out, '功能权限对话框', '查看功能权限', document, 900)
    if (find('公司最高负责人')) { await click('公司最高负责人', document, 600); out.push(audit('公司最高负责人')) }
    await shell(out)
    return out
  }

  // 职责设置：按职责看（日常 / 进阶 / 运维、改动摘要、公司超级管理员只读）→ 按类别看（矩阵、改动摘要）
  states.roles = async () => {
    const out = []
    await waitFor(() => find('养殖员'), 5000)
    out.push(audit('按职责看'))
    const on = [...document.querySelectorAll('main button[role=switch][aria-checked=false]:not(:disabled)')].find(visibleEl)
    if (on) { on.click(); await sleep(450); out.push(audit('按职责看：有改动')) }
    for (const tier of ['进阶', '运维']) { const t = find(tier, document, '[role=radio]'); if (t) { t.click(); await sleep(250); out.push(audit('按职责看：' + tier)) } }
    if (find('公司超级管理员')) { await click('公司超级管理员', document, 300); out.push(audit('公司超级管理员只读')) }
    const view = find('按类别看', document, '[role=radio]')
    if (view) {
      view.click(); await sleep(400); out.push(audit('按类别看'))
      const cell = [...document.querySelectorAll('main button.roles-dot:not(:disabled)')].find(visibleEl)
      if (cell) { cell.click(); await sleep(300); out.push(audit('按类别看：有改动')) }
      if (find('设备运维')) { await click('设备运维', document, 300); out.push(audit('按类别看：设备运维')) }
    } else out.push({ label: '按类别看（找不到切换）', n: 1 })
    await shell(out)
    return out
  }

  states.identity = async () => {
    const out = [audit('列表')]
    await click('新增用户', document, 500); out.push(audit('新增用户-手机号'))
    const radios = [...document.querySelectorAll('input[type=radio]')].filter(visibleEl)
    if (radios[1]) { radios[1].click(); await sleep(300); out.push(audit('新增用户-密码')) }
    if (find('收起新增用户')) await click('收起新增用户', document, 300)
    const edit = findAll('查看与维护')[0]
    if (edit) {
      edit.click(); await sleep(900)
      out.push(audit('维护面板'))
      for (const name of ['新增角色授权', '撤销既有角色']) if (find(name)) { await click(name, document, 400); out.push(audit('维护:' + name)) }
      await closeOverlay(); if (find('关闭编辑')) await click('关闭编辑', document, 300)
    }
    await shell(out)
    return out
  }

  states.alertList = async () => {
    const out = []
    const main = document.querySelector('main')
    await waitFor(() => find(/^我来处理：/, main), 5000)
    out.push(boardGrid('直达预警列表'))
    for (const name of ['进行中', '处理中', '已结束']) { await click(name, main, 600); out.push(audit('列表:' + name)) }
    if (find('加载更多', main)) { await click('加载更多', main, 600); out.push(audit('加载更多')) }
    await click('处理中', main, 600)
    if (find(/^查看：/, main)) {
      await click(/^查看：/, main, 700); out.push(audit('抽屉-已认领'))
      const d = overlay()
      if (d) {
        findAll('查看明细', d).forEach(b => b.click()); await sleep(200)
        const handled = find('已处理', d); if (handled) { handled.click(); await sleep(400); out.push(audit('抽屉-处理表单')) }
        await closeOverlay()
      }
    }
    await click('进行中', main, 600)
    // 未认领的预警先“查看”：抽屉只读详情，处理区只有“我来处理”
    const openRow = [...main.querySelectorAll('.alert-row')].find(r => find(/^我来处理：/, r) && find(/^查看：/, r))
    if (openRow) { await click(/^查看：/, openRow, 700); out.push(audit('抽屉-未认领查看')); await closeOverlay() }
    const rows = [...main.querySelectorAll('.alert-row')]
    const dev = rows.find(r => r.textContent.includes('设备离线')) || rows[0]
    if (dev && find(/^我来处理：/, dev)) {
      await click(/^我来处理：/, dev, 800); out.push(audit('抽屉-设备'))
      const d = overlay(); const handled = d && find('已处理', d)
      if (handled) { handled.click(); await sleep(300); out.push(audit('抽屉-校验提示')) }
      await closeOverlay()
    }
    await shell(out)
    return out
  }

  states.alertSettings = async () => {
    const out = []
    await waitFor(() => find('保存提醒项'), 5000)
    out.push(boardGrid('直达提醒设置'))
    out.push(audit('提醒设置'))
    const picker = document.querySelector('.alert-settings__picker select')
    if (picker && visibleEl(picker)) { await pickOption(picker, 1, 700) } else { const items = [...document.querySelectorAll('.alert-pond-list__item')]; if (items[1]) { items[1].click(); await sleep(700) } }
    out.push(audit('第二口塘'))
    const level = document.querySelector('fieldset.alert-level')
    if (level) { const inputs = level.querySelectorAll('input'); if (inputs[2]) { setVal(inputs[2], '9'); await sleep(80); await click('保存提醒项', document, 400); out.push(audit('校验提示')) } }
    await click('发送测试提醒', document, 700); out.push(audit('测试结果'))
    await tryOpen(out, '公司默认值对话框', '公司默认值')
    await shell(out)
    return out
  }

  states.farm = async () => {
    const out = []
    // 本机切换身份进入公司
    if (!document.querySelector('select[aria-label="生产管理功能"]')) {
      const sw = await waitFor(() => find('切换身份'), 5000)
      if (sw) { sw.click(); await sleep(1200) }
      const org = [...document.querySelectorAll('select')].find(s => [...s.options].some(o => o.value === 'org-mock-1'))
      if (org) { setVal(org, 'org-mock-1'); await sleep(1500) }
    }
    const fn = await waitFor(() => document.querySelector('select[aria-label="生产管理功能"]'), 5000)
    if (!fn) return [{ label: 'farm 未进入公司', n: 1 }]
    const names = [...fn.options].map(o => [o.value, text(o)])
    for (const [value, name] of names) {
      const sel = document.querySelector('select[aria-label="生产管理功能"]')
      setVal(sel, value); await sleep(1100)
      const ws = document.querySelector('.farm-workspace') || document
      ws.querySelectorAll('details').forEach(x => { x.open = true }); await sleep(250)
      out.push(audit('功能:' + name))
      // 每个功能里打开前几个不同的操作弹层
      const buttons = [...ws.querySelectorAll('.farm-actions button')].filter(b => !b.disabled && visibleEl(b))
      const seen = new Set()
      for (const b of buttons) {
        const t = text(b); if (seen.has(t) || seen.size >= 4) continue; seen.add(t)
        b.click(); await sleep(600)
        const d = overlay()
        if (d) { d.querySelectorAll('details').forEach(x => { x.open = true }); await sleep(150); out.push(audit('功能:' + name + ' > ' + t)); await closeOverlay() }
      }
    }
    return out
  }

  states.gateway = async () => {
    const out = []
    const pond = selectByLabel('当前塘口')
    if (pond) { await waitFor(() => pond.options.length > 1, 4000); await pickOption(pond, 1, 1500) }
    document.querySelectorAll('main details').forEach(x => { x.open = false })
    out.push(audit('页面'))
    // 需要先选盒子才显示内容的页面（采集配置、采集程序升级等）
    const box = [...document.querySelectorAll('main select')].find(s => visibleEl(s) && !s.value && s.labels && s.labels[0] && /盒子|网关/.test(text(s.labels[0])))
    if (box && await pickOption(box, 1, 1200)) out.push(audit('已选盒子'))
    if (document.querySelector('main details')) { document.querySelectorAll('main details').forEach(x => { x.open = true }); await sleep(200); out.push(audit('展开全部 details')); document.querySelectorAll('main details').forEach(x => { x.open = false }) }
    await eachTab(out, '', document.querySelector('main') || document)
    for (const name of ['新建基地', '新建网关', '编辑', '状态与高级维护', '查看需修正字段', '点击选择所属基地']) if (find(name, document.querySelector('main') || document)) await tryOpen(out, '打开:' + name, name, document.querySelector('main') || document)
    await shell(out)
    return out
  }

  // 安装新盒子向导（gateway-local.html?p=portal-gateway，假数据）：选塘口 → 登记 → 名称必填 → 继续未装完的盒子（连接 / 等待上线）
  states.wizard = async () => {
    const out = [audit('选塘口（未选）')]
    const base = await waitFor(() => selectByLabel('基地'), 4000)
    if (base) await pickOption(base, 1, 1200)
    const pond = await waitFor(() => selectByLabel('当前塘口'), 4000)
    if (pond) { await waitFor(() => pond.options.length > 1, 4000); await pickOption(pond, 1, 1500) }
    out.push(scopeAligned('已选塘口（范围已选，左对齐）'))
    if (find('下一步：连接盒子')) {
      await click('下一步：连接盒子', document, 1500)
      out.push(audit('登记盒子（含未装完列表）'))
      if (find('下一步：连接盒子')) { await click('下一步：连接盒子', document, 400); out.push(audit('名称必填提示')) }
      const waiting = [...document.querySelectorAll('.install-resume__list li')].find(li => /等待盒子上线/.test(text(li)))
      const draft = [...document.querySelectorAll('.install-resume__list li')].find(li => /等待连接盒子/.test(text(li)))
      const target = waiting || draft
      if (target) { target.querySelector('button').click(); await sleep(1500); out.push(audit(waiting ? '完成：等待上线' : '连接盒子')) }
    }
    out.push(...[audit('页面末尾')])
    return out
  }

  states.governance = async () => {
    const out = []
    await sleep(300)
    out.push(audit('页面'))
    await eachTab(out, '')
    for (const name of ['查看申请', '查看与处理', '依据协议新增指标', '修改指标', '停用指标', '查看变更', '历史查询']) if (find(name)) await tryOpen(out, '打开:' + name, name)
    const firstRowButton = document.querySelector('.ds-table tbody button, table tbody button')
    if (firstRowButton) { const label = text(firstRowButton).slice(0, 20); firstRowButton.click(); await sleep(700); const d = overlay(); out.push(audit('行按钮:' + label)); if (d) await closeOverlay() }
    if (find('下一页')) { await click('下一页', document, 400); out.push(audit('下一页')) }
    return out
  }

  states.system = async () => {
    const out = [audit('页面')]
    if (find('查看告警')) await tryOpen(out, '告警详情', '查看告警', document, 900)
    const row = document.querySelector('.sys-row-link'); if (row) { row.click(); await sleep(700); out.push(audit('记录详情')); await closeOverlay() }
    if (find('查看详情')) await tryOpen(out, '任务详情', '查看详情', document, 900)
    if (find('下一页')) { await click('下一页', document, 400); out.push(audit('下一页')) }
    await shell(out)
    return out
  }

  // 大屏版面几何（F1）：≥1101 宽时地图面板不低于视口 45%（且不低于 380px；矮屏 ≤850 高以一屏放下为先，保底 240px），窄屏地图不低于 300px；≥1101 宽、≥768 高时主屏不滚动
  function screenGeometry(label) {
    const main = document.querySelector('.command-single-viewport'), map = main && main.querySelector('.command-map-panel')
    if (!map) return { label, n: 0 }
    const zoom = parseFloat(getComputedStyle(main).getPropertyValue('--sc-zoom')) || 1
    const width = innerWidth / zoom, height = innerHeight / zoom, problems = []
    const panel = map.getBoundingClientRect().height, stage = map.querySelector('.screen-map-stage')
    if (width > 1100 && height > 850 && panel < Math.max(380, height * 0.45) - 1) problems.push(`地图面板 ${Math.round(panel)}px，低于 max(380, 45%视口)`)
    if (width > 1100 && height <= 850 && panel < 239) problems.push(`矮屏地图面板 ${Math.round(panel)}px，低于 240px`)
    if (width <= 1100 && stage && stage.getBoundingClientRect().height < 300) problems.push(`窄屏地图 ${Math.round(stage.getBoundingClientRect().height)}px，低于 300px`)
    if (width > 1100 && height >= 768 && main.scrollHeight > main.clientHeight + 1) problems.push(`${Math.round(width)}×${Math.round(height)} 主屏需要滚动 ${main.scrollHeight - main.clientHeight}px`)
    // 预警栏：本塘预警摘要整组可见（不被挤出栏外）、不截半条、收起了预警时下方不留大块空白
    const items = main.querySelector('.command-alert-overview .command-alert-items')
    const fitBox = items && (items.querySelector(':scope > .command-alert-main') || items)
    if (width > 1100 && fitBox) {
      const outer = items.getBoundingClientRect(), box = fitBox.getBoundingClientRect()
      if (fitBox !== items && (box.height < 30 || box.left >= outer.right - 10 || box.top >= outer.bottom - 10)) problems.push(`本塘预警摘要不可见（${Math.round(box.height)}px）`)
      if ([...fitBox.querySelectorAll(':scope > .command-alert-item')].some(item => item.getBoundingClientRect().bottom > box.bottom + 1)) problems.push('预警摘要有被截半的条目')
      const more = fitBox.querySelector(':scope > .command-alert-more'), last = [...fitBox.children].filter(child => child.getClientRects().length).pop()
      if (more && /还有 ≥?[1-9]\d* 条/.test(text(more)) && !fitBox.querySelector(':scope > .command-alert-item')) problems.push('有预警却一条都没显示，只剩“还有 N 条”')
      if (more && /还有 ≥?\d+ 条/.test(text(more)) && last && box.bottom - last.getBoundingClientRect().bottom > 160) problems.push(`预警栏收起了预警却留空 ${Math.round(box.bottom - last.getBoundingClientRect().bottom)}px`)
    }
    // 地图放大后信息卡应收成小标签（≥1101 宽、信息卡叠在地图上时）
    const mapBox = map.querySelector('.screen-map')
    if (width > 1100 && mapBox && mapBox.dataset.card === 'collapsed') {
      const chip = mapBox.querySelector('.screen-map-detail-chip'), card = mapBox.querySelector('.screen-map-detail')
      if (!visibleEl(chip) || visibleEl(card)) problems.push('地图放大后信息卡没有收起')
    }
    // 全国视图：矮屏（≤850 高）信息卡一开始是小标签，其他高度是完整信息卡
    if (width > 1100 && mapBox && mapBox.dataset.card === 'default') {
      const chip = visibleEl(mapBox.querySelector('.screen-map-detail-chip')), card = visibleEl(mapBox.querySelector('.screen-map-detail'))
      if (height <= 850 && (!chip || card)) problems.push('矮屏信息卡没有以小标签开始')
      if (height > 850 && (chip || !card)) problems.push('正常高度信息卡没有展开')
    }
    return { label, n: problems.length, detail: problems.length ? { geometry: problems } : undefined }
  }

  states.screen = async () => {
    const out = []
    const pondSelect = document.querySelector('select[aria-label="选择塘口"]')
    if (pondSelect && !pondSelect.value && pondSelect.options.length > 1) await pickOption(pondSelect, 1, 1500)
    await sleep(500)
    out.push(audit('主屏'))
    out.push(screenGeometry('主屏版面'))
    const dock = [...document.querySelectorAll('.command-module-dock > button')].map(b => text(b))
    const extra = findAll(/全部指标与趋势|查看全部预警与处置/).map(b => text(b))
    for (const name of [...dock, ...extra]) {
      const button = find(name); if (!button) continue
      button.click(); await sleep(800)
      const dialog = document.querySelector('dialog[open]') || overlay()
      if (!dialog) { out.push(audit(name)); continue }
      const tabs = [...dialog.querySelectorAll('.command-detail-tabs button, [role=tab]')]
      const explain = [...dialog.querySelectorAll('button')].find(b => text(b) === '查看原因')
      if (explain) { out.push(audit(name + ' / 列表')); explain.click(); await sleep(1300); out.push(audit(name + ' / 预警原因')) }
      else if (tabs.length) { for (const tab of tabs) { tab.click(); await sleep(500); out.push(audit(name + ' / ' + text(tab))) } }
      else out.push(audit(name))
      const close = dialog.querySelector('header button'); if (close) close.click(); else dialog.dispatchEvent(new Event('cancel'))
      await sleep(300)
    }
    // 读数卡：点卡片打开同一详情并定位到该项；读数多时翻到下一组
    const card = [...document.querySelectorAll('.command-sensor-value')].filter(visibleEl).pop()
    if (card) {
      card.click(); await sleep(800)
      const dialog = document.querySelector('dialog[open]')
      out.push(audit('读数卡详情'))
      const close = dialog && dialog.querySelector('header button'); if (close) close.click(); else if (dialog) dialog.dispatchEvent(new Event('cancel'))
      await sleep(300)
    }
    const nextReadings = find('下一组传感器')
    if (nextReadings && !nextReadings.disabled) { nextReadings.click(); await sleep(400); out.push(audit('读数下一组')) }
    // 矮屏全国视图：小标签点开看信息卡，再收起
    const startChip = [...document.querySelectorAll('.command-map-panel .screen-map[data-card=default] .screen-map-detail-chip')].find(visibleEl)
    if (startChip) {
      startChip.click(); await sleep(400); out.push(audit('矮屏：信息卡展开'))
      const collapse = [...document.querySelectorAll('.screen-map-detail-collapse')].find(visibleEl); if (collapse) { collapse.click(); await sleep(300) }
    }
    // 地图放大：信息卡收成小标签；点开后再看（带“收起信息卡”）；最后回到全国视图
    const zoomIn = find('放大地图')
    if (zoomIn && !zoomIn.disabled) {
      zoomIn.click(); await sleep(500); zoomIn.click(); await sleep(600)
      out.push(audit('地图放大：信息卡收起')); out.push(screenGeometry('地图放大：版面'))
      const chip = [...document.querySelectorAll('.screen-map-detail-chip')].find(visibleEl)
      if (chip) { chip.click(); await sleep(400); out.push(audit('地图放大：信息卡展开')) }
      const reset = find('重置地图缩放'); if (reset) { reset.click(); await sleep(400) }
    }
    const remote = find(/查看基地遥感/)
    if (remote) { remote.click(); await sleep(1500); out.push(audit('基地遥感')); const d = document.querySelector('dialog.rs-dialog'); if (d) { const c = d.querySelector('header button'); c ? c.click() : d.dispatchEvent(new Event('cancel')) } await sleep(300) }
    const lunar = document.querySelector('.screen-lunar-toggle')
    if (lunar) { lunar.click(); await sleep(800); out.push(audit('农事日历')); const d = document.querySelector('dialog[open]'); const c = d && d.querySelector('header button'); if (c) c.click(); await sleep(300) }
    return out
  }

  states.inventory = async () => {
    const buttons = [...new Set([...document.querySelectorAll('button, [role=tab], select, a')].filter(visibleEl).map(b => b.tagName[0] + ':' + (b.getAttribute('aria-label') || text(b)).slice(0, 30)))]
    return [{ label: buttons.join(' ‖ '), n: 0 }]
  }

  window.__runStates = async name => {
    const fn = states[name]
    if (!fn) return [{ label: '未知状态脚本 ' + name, n: 1 }]
    try { return await fn(h) } catch (error) { return [{ label: 'ERROR ' + (error && error.message), n: 1 }] }
  }
})()
