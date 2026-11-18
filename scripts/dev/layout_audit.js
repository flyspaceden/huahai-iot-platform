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

  /** 位于固定/吸顶层（弹层、吸顶表头、提示）里的元素，重叠是设计行为，不算问题。 */
  function inLayer(element) {
    for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
      const position = getComputedStyle(node).position
      if (position === 'fixed' || position === 'sticky') return true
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
    const record = (element, style) => {
      if (seen.has(element)) return
      seen.add(element)
      if (CLIPPING.has(style.overflowX) || CLIPPING.has(style.overflowY)) { if (!hasFullText(element)) clipped.push({ element }) }
      else wide.push({ element })
    }
    const elements = [root, ...root.querySelectorAll('*')]

    for (const element of elements) {
      if (SKIP_TAGS.has(element.tagName) || element.closest('svg')) continue
      const style = getComputedStyle(element)
      const rect = element.getBoundingClientRect()
      if (!visible(element, style, rect)) continue
      if ((ownText(element) || CONTROL_TAGS.has(element.tagName)) && !inLayer(element)) leaves.push({ element, rect })
      // 内联元素没有自己的宽度（clientWidth=0），由其块级祖先代为检查
      if (!withText.has(element) || style.display === 'inline' || style.display === 'contents' || NO_OVERFLOW_CHECK.has(element.tagName)) continue
      // 自己能滚动（如表格外框、标签页条）不是问题；它会裁剪内容，所以内部溢出也不会冒到祖先
      if (SCROLLABLE.has(style.overflowX) || SCROLLABLE.has(style.overflowY)) continue
      const overX = element.scrollWidth > element.clientWidth + 1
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
      if (text.right > inner.right + 1 || text.left < inner.left - 1) record(box, style)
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
