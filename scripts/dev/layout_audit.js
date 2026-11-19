/*
 * 版面审计：在浏览器里检查当前页面有没有文字撑破、被裁剪却看不到全文、元素重叠、整页横向滚动。
 * 无依赖，可直接粘贴到浏览器控制台，或经 CDP Runtime.evaluate 执行：
 *   - 粘贴整个文件后调用：layoutAudit()            // 审计 document.body
 *   - 或：layoutAudit(document.querySelector('main'), { maxOverlaps: 50 })
 *   - CDP：evaluate(`${fileText}; JSON.stringify(layoutAudit())`)
 * 返回 { overflowing:[{selector,text}], clippedNoTitle:[{selector,text}], overlaps:[{a,b}], pageScrollX:boolean }，
 * 四项都为空/false 才算通过（设计说明 §6.6）。
 */
(function (global) {
  const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'NOSCRIPT', 'TEMPLATE', 'svg', 'SVG', 'PATH', 'BR', 'HTML', 'BODY', 'OPTION', 'OPTGROUP'])
  const CONTROL_TAGS = new Set(['INPUT', 'SELECT', 'TEXTAREA', 'BUTTON', 'IMG', 'VIDEO', 'CANVAS', 'IFRAME'])
  // 这些元素的 scrollWidth 不反映文字是否放得下（或没有文字），不做溢出检查；按钮、链接、标签、单元格都要检查
  const NO_OVERFLOW_CHECK = new Set(['INPUT', 'SELECT', 'TEXTAREA', 'IMG', 'VIDEO', 'CANVAS', 'IFRAME'])
  const SCROLLABLE = new Set(['auto', 'scroll'])
  const CLIPPING = new Set(['hidden', 'clip'])

  /** 短选择器：最多 4 层 tag.class:nth-child(n)，例如 div.ds-card:nth-child(2) > span.ds-truncate:nth-child(1)。 */
  function selectorOf(element) {
    const parts = []
    let node = element
    while (node && node.nodeType === 1 && node.tagName !== 'BODY' && parts.length < 4) {
      let part = node.tagName.toLowerCase()
      if (node.id) { parts.unshift(`${part}#${node.id}`); break }
      const cls = Array.from(node.classList).find(name => !/^(is-|has-)/.test(name))
      if (cls) part += `.${cls}`
      if (node.parentElement) part += `:nth-child(${Array.prototype.indexOf.call(node.parentElement.children, node) + 1})`
      parts.unshift(part)
      node = node.parentElement
    }
    return parts.join(' > ')
  }

  /** 标出含有可见文字（任意深度）的元素：一次遍历文字节点，向上标记祖先。 */
  function elementsWithText(root) {
    const marked = new Set()
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim()) continue
      for (let el = node.parentElement; el && !marked.has(el); el = el === root ? null : el.parentElement) marked.add(el)
    }
    return marked
  }

  /** 只保留最深的问题元素：祖先因为子元素溢出而一起“溢出”时，不重复报告祖先。 */
  function deepest(items) {
    return items.filter(item => !items.some(other => other !== item && item.element.contains(other.element)))
  }

  function ownText(element) {
    let text = ''
    for (const child of element.childNodes) if (child.nodeType === 3) text += child.textContent
    return text.replace(/\s+/g, ' ').trim()
  }

  function shortText(element) {
    const text = (element.innerText || element.textContent || element.value || '').replace(/\s+/g, ' ').trim()
    return text.length > 60 ? `${text.slice(0, 57)}…` : text
  }

  /**
   * 没有被渲染出来的元素：关闭的 <details> 里除 <summary> 外的内容（浏览器仍可能给出残留尺寸，
   * 会造成假的重叠/溢出）、内容可见性被设为 hidden 的子树、带 hidden 属性的子树。
   */
  function notRendered(element) {
    for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
      if (node.hasAttribute('hidden') && node.getAttribute('hidden') !== 'until-found' && getComputedStyle(node).display === 'none') return true
      const parent = node.parentElement
      if (parent && parent.tagName === 'DETAILS' && !parent.open && node.tagName !== 'SUMMARY') return true
      if (node !== element && getComputedStyle(node).contentVisibility === 'hidden') return true
    }
    return false
  }

  /** 读屏专用隐藏（1px 裁剪）或透明的元素不参与审计。 */
  function visible(element, style, rect) {
    if (notRendered(element)) return false
    if (style.display === 'none' || style.visibility === 'hidden' || style.visibility === 'collapse') return false
    if (Number(style.opacity) === 0) return false
    if (rect.width < 2 || rect.height < 2) return false
    if (style.position === 'absolute' && rect.width <= 1.5 && rect.height <= 1.5) return false
    return true
  }

  const POPUP = '[role=listbox],[role=menu],[role=tooltip],[popover]'
  /**
   * 位于固定/吸顶层（弹层、吸顶表头、提示）里的元素，重叠是设计行为，不算问题。
   * 绝对定位且有层级的下拉弹出层（含 listbox/menu/tooltip 的浮层，如自定义下拉框的选项面板）同理：它本来就盖在下面的内容上。
   */
  function inLayer(element) {
    for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
      const style = getComputedStyle(node)
      if (style.position === 'fixed' || style.position === 'sticky') return true
      if (style.position === 'absolute' && style.zIndex !== 'auto' && (node.matches(POPUP) || node.querySelector(POPUP))) return true
    }
    return false
  }

  /** 自己或祖先（最多 3 层）有 title / aria-label，悬停或读屏能拿到全文。 */
  function hasFullText(element) {
    for (let node = element, depth = 0; node && node.nodeType === 1 && depth < 4; node = node.parentElement, depth += 1) {
      if (node.getAttribute('title') || node.getAttribute('aria-label')) return true
    }
    return false
  }

  /**
   * 叶子矩形按祖先的裁剪框（overflow 不是 visible 的祖先）求交：滚动容器里被滚出可视区的内容
   * 实际看不到，不应再与容器外的元素算作重叠；完全被裁掉的叶子不参与重叠检查。
   */
  function clippedRect(element, rect) {
    let r = { left: rect.left, top: rect.top, right: rect.right, bottom: rect.bottom }
    for (let node = element.parentElement; node && node.nodeType === 1; node = node.parentElement) {
      const s = getComputedStyle(node)
      if (s.overflowX === 'visible' && s.overflowY === 'visible') continue
      const b = node.getBoundingClientRect()
      r = { left: Math.max(r.left, b.left), top: Math.max(r.top, b.top), right: Math.min(r.right, b.right), bottom: Math.min(r.bottom, b.bottom) }
      if (r.right - r.left <= 2 || r.bottom - r.top <= 2) return null
    }
    return r
  }

  /**
   * 打开着的模态层（aria-modal 对话框/抽屉，或 showModal() 打开的 <dialog>）。模态层打开时，后面的页面是被遮罩盖住的
   * 惰性背景：为防止背景跟着滚动，外壳会把滚动容器临时设为 overflow:hidden（滚动锁）。这只是“暂时不能滚”，
   * 内容并没有被截断，关掉模态层就能滚到，所以只在纵向、且该容器不包含模态层本身时，不算“裁剪无全文”。
   */
  function openModal(root) {
    for (const node of root.querySelectorAll('[aria-modal="true"], dialog[open]')) {
      if (node.tagName === 'DIALOG' && !node.matches(':modal')) continue
      const rect = node.getBoundingClientRect()
      if (visible(node, getComputedStyle(node), rect)) return node
    }
    return null
  }
  function scrollLockedBehind(element, modal) {
    if (!modal || element.scrollWidth > element.clientWidth + 1) return false
    if (!element.contains(modal)) return true
    // 模态层写在这个容器里面、但处在固定定位的层里（相对视口定位，不受该容器 overflow 裁剪）：容器本身仍是被锁住的背景
    for (let node = modal; node && node !== element; node = node.parentElement) if (getComputedStyle(node).position === 'fixed') return true
    return false
  }

  // 全角标点：Chrome 默认 text-spacing-trim 会让行尾的闭标点（、。，）」…）把空白的后半格“挂”在行框外，
  // 行首的开标点把空白的前半格挂在行框外。字形墨迹在框内，只是 Range 量到的是整格宽度，不算溢出。
  const CLOSING = /[、。，．：；！？）］｝〕〉》」』】〙〗’”]/
  const OPENING = /[（［｛〔〈《「『【〘〖‘“]/
  /** 文字节点里超出边界的每个字都只是全角标点的空白半格时返回 true。只在已量到溢出时调用（逐字测量较慢）。 */
  function onlyPunctuationHangs(node, inner, range) {
    const value = node.textContent
    for (let i = 0; i < value.length; i += 1) {
      range.setStart(node, i); range.setEnd(node, i + 1)
      const box = range.getBoundingClientRect()
      if (box.width === 0) continue
      if (box.right > inner.right + 1 && !(CLOSING.test(value[i]) && box.left + box.width / 2 <= inner.right + 1)) return false
      if (box.left < inner.left - 1 && !(OPENING.test(value[i]) && box.right - box.width / 2 >= inner.left - 1)) return false
    }
    return true
  }

  /** 元素的横向溢出只来自（任意深度的）文字里全角标点挂出的空白半格：不超过半个字宽，所有子元素的框都在内侧。 */
  function hangOnly(element, style) {
    if (element.scrollWidth - element.clientWidth > parseFloat(style.fontSize) / 2 + 1) return false
    const rect = element.getBoundingClientRect()
    const inner = { left: rect.left + parseFloat(style.borderLeftWidth), right: rect.right - parseFloat(style.borderRightWidth) }
    for (const child of element.querySelectorAll('*')) {
      const r = child.getBoundingClientRect()
      if (r.width && (r.right > inner.right + 1 || r.left < inner.left - 1)) return false
    }
    const range = document.createRange()
    const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT)
    let hangs = false
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim()) continue
      range.selectNodeContents(node)
      const t = range.getBoundingClientRect()
      if (t.right <= inner.right + 1 && t.left >= inner.left - 1) continue
      if (!onlyPunctuationHangs(node, inner, range)) return false
      hangs = true
    }
    return hangs
  }

  function intersects(a, b) {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left)
    const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top)
    return w > 2 && h > 2
  }

  function layoutAudit(root, options) {
    root = root || document.body
    options = options || {}
    const limit = options.maxItems || 200
    const wide = []
    const clipped = []
    const leaves = []
    const withText = elementsWithText(root)
    const seen = new Set()
    const modal = openModal(root)
    const record = (element, style) => {
      if (seen.has(element)) return
      seen.add(element)
      if (CLIPPING.has(style.overflowX) || CLIPPING.has(style.overflowY)) { if (!hasFullText(element) && !scrollLockedBehind(element, modal)) clipped.push({ element }) }
      else wide.push({ element })
    }
    const elements = [root, ...root.querySelectorAll('*')]

    for (const element of elements) {
      if (SKIP_TAGS.has(element.tagName) || element.closest('svg')) continue
      const style = getComputedStyle(element)
      const rect = element.getBoundingClientRect()
      if (!visible(element, style, rect)) continue
      if ((ownText(element) || CONTROL_TAGS.has(element.tagName)) && !inLayer(element)) { const clip = clippedRect(element, rect); if (clip) leaves.push({ element, rect: clip }) }
      // 内联元素没有自己的宽度（clientWidth=0），由其块级祖先代为检查
      if (!withText.has(element) || style.display === 'inline' || style.display === 'contents' || NO_OVERFLOW_CHECK.has(element.tagName)) continue
      // 自己能滚动（如表格外框、标签页条）不是问题；它会裁剪内容，所以内部溢出也不会冒到祖先
      if (SCROLLABLE.has(style.overflowX) || SCROLLABLE.has(style.overflowY)) continue
      const overX = element.scrollWidth > element.clientWidth + 1 && !hangOnly(element, style)
      const overY = element.scrollHeight > element.clientHeight + 1 && CLIPPING.has(style.overflowY)
      if (!overX && !overY) continue
      record(element, style)
    }
    // 第二道检查：逐个文字节点量出文字实际占的矩形，超出所在块的边框内侧即为溢出。
    // 表格单元格等元素的 scrollWidth 不一定反映文字溢出，这一步把它们补上。
    const range = document.createRange()
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim()) continue
      let box = node.parentElement
      while (box && box !== root && ['inline', 'contents'].includes(getComputedStyle(box).display)) box = box.parentElement
      if (!box || seen.has(box) || SKIP_TAGS.has(box.tagName) || box.closest('svg') || NO_OVERFLOW_CHECK.has(box.tagName)) continue
      const style = getComputedStyle(box)
      const rect = box.getBoundingClientRect()
      if (!visible(box, style, rect) || SCROLLABLE.has(style.overflowX) || SCROLLABLE.has(style.overflowY)) continue
      range.selectNodeContents(node)
      const text = range.getBoundingClientRect()
      if (text.width === 0) continue
      const inner = { left: rect.left + parseFloat(style.borderLeftWidth), right: rect.right - parseFloat(style.borderRightWidth) }
      if ((text.right > inner.right + 1 || text.left < inner.left - 1) && !onlyPunctuationHangs(node, inner, range)) record(box, style)
    }
    const toEntry = item => ({ selector: selectorOf(item.element), text: shortText(item.element) })
    const overflowing = deepest(wide).slice(0, limit).map(toEntry)
    const clippedNoTitle = deepest(clipped).slice(0, limit).map(toEntry)
    const overlaps = []

    // 重叠：只比较文字叶子与控件，且两者互不包含；按 top 排序后做扫描线，避免 O(n²) 全量比较
    leaves.sort((a, b) => a.rect.top - b.rect.top)
    const maxOverlaps = options.maxOverlaps || limit
    for (let i = 0; i < leaves.length && overlaps.length < maxOverlaps; i += 1) {
      const a = leaves[i]
      for (let j = i + 1; j < leaves.length && leaves[j].rect.top < a.rect.bottom - 2; j += 1) {
        const b = leaves[j]
        if (a.element.contains(b.element) || b.element.contains(a.element)) continue
        if (!intersects(a.rect, b.rect)) continue
        overlaps.push({ a: selectorOf(a.element), b: selectorOf(b.element), text: `${shortText(a.element)} ⟷ ${shortText(b.element)}` })
        if (overlaps.length >= maxOverlaps) break
      }
    }

    const doc = document.documentElement
    const pageScrollX = Math.max(doc.scrollWidth, document.body.scrollWidth) > doc.clientWidth + 1
    return { overflowing, clippedNoTitle, overlaps, pageScrollX }
  }

  global.layoutAudit = layoutAudit
  if (typeof module !== 'undefined' && module.exports) module.exports = layoutAudit
  return layoutAudit
})(typeof window !== 'undefined' ? window : globalThis)
